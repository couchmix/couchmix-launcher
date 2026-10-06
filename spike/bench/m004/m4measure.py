#!/usr/bin/env python3
"""Milestone 004, task 3: measure one launcher candidate on the Pi.

  m4measure.py CANDIDATE [--phases switch,start,...] [--out DIR]

CANDIDATE is a, a2, b or c (proto/<x>'s user units), or q: the Qt launcher
in the repo's launcher/ (milestone 005), as couchmix-launcher.service, in
milestone 014's model: its "library" is home (the row, then All games),
its game page Game info (from a tile's Options: A on a game starts it),
and its keyboard Add a game (All games' last tile).
Run it on the Pi as
the console user with couchmix.target up; run-pi.sh starts it detached.
It stops every other launcher unit, starts the candidate's, and runs the
phases in order (all by default), writing <out>/result.json after each:

  switch    stop the other launchers, start this one, wait for its first frame
  start     kill -9 to the first frame with the library on it, 5 times; then
            stop, drop the page cache, start, 3 times
  mem_rest  RSS, PSS and GPU memory after 20 s in the library, untouched
  cpu       30 s each: library untouched (the attract loop), animating
            (focus moves every 0.5 s), static (a game page), with 10 s splits
  shots     grim screenshots of the library and a game page
  browse    5 minutes of scripted browsing with the uinput pad, then memory
  hidden    30 s of CPU behind the probe cart
  home      the bench's home_resume_coop check (its own uinput pad)
  games     uncapped probe, blocks4-wat and apitest, 15 s each,
            with the launcher hidden and with its unit stopped, 3 rounds

"First frame with the library on it" is each slice's own record: first_frame
(A, A2: its first present), first_content (B and Q: the first frame that
isn't the clear one), first_paint (C: two rAFs after the window is shown).
None of them logs "painted" at start, only after a state change.
"""

import argparse
import json
import os
import random
import re
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m4lib  # noqa: E402
from m4lib import bench  # noqa: E402

os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
os.environ.setdefault("WAYLAND_DISPLAY", "wayland-0")
RT = os.environ["XDG_RUNTIME_DIR"]
HOME = os.path.expanduser("~")
RESULTS = os.path.join(HOME, "couchmix", "results")
LAUNCHERS = ("couchmix-launcher.service", "couchmix-launcher-a.service", "couchmix-launcher-a2.service",
             "couchmix-launcher-b.service", "couchmix-launcher-c.service")
CANDIDATES = {
    "a": {"unit": "couchmix-launcher-a.service", "first": "first_frame", "page": "page", "kb": "add"},
    "a2": {"unit": "couchmix-launcher-a2.service", "first": "first_frame", "page": "page", "kb": "add"},
    "b": {"unit": "couchmix-launcher-b.service", "first": "first_content", "page": "page", "kb": "keyboard"},
    "c": {"unit": "couchmix-launcher-c.service", "first": "first_paint", "page": "game", "kb": "add"},
    "q": {"unit": "couchmix-launcher.service", "first": "first_content", "page": "game", "kb": "add"},
}
START_KINDS = ("launcher_start", "first_frame", "first_content", "first_paint", "painted", "window_shown",
               "ready_to_show")
PHASES = ("switch", "start", "mem_rest", "cpu", "shots", "browse", "hidden", "home", "games")
CARTS = ("probe.wasc", "blocks4-wat.wasc", "apitest.wasc")


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def median(xs):
    return round(statistics.median(xs), 4) if xs else None


def spread(xs):
    return [round(min(xs), 4), round(max(xs), 4)] if xs else None


class Run:
    def __init__(self, cand, out):
        self.name = cand
        self.c = CANDIDATES[cand]
        self.unit = self.c["unit"]
        self.out = out
        os.makedirs(out, exist_ok=True)
        self.res = {"candidate": cand, "unit": self.unit, "phases": {}, "errors": []}
        path = os.path.join(out, "result.json")
        if os.path.exists(path):
            with open(path) as f:
                self.res = json.load(f)
            self.res.setdefault("errors", [])
        self.log = m4lib.Tail(os.path.join(RESULTS, "launcher.jsonl"))
        self.events = m4lib.Tail(os.path.join(RESULTS, "events.jsonl"))
        self.input = m4lib.Tail(os.path.join(RESULTS, "input.jsonl"))
        self.sup = bench.Sup(os.path.join(RT, "couchmix.sock"))
        self.pad = None

    def save(self):
        with open(os.path.join(self.out, "result.json.part"), "w") as f:
            json.dump(self.res, f, indent=1)
        os.replace(os.path.join(self.out, "result.json.part"), os.path.join(self.out, "result.json"))
        self.log.poll()
        with open(os.path.join(self.out, "launcher.jsonl"), "a") as f:
            for r in self.log.seen[getattr(self, "_saved", 0):]:
                f.write(json.dumps(r) + "\n")
        self._saved = len(self.log.seen)

    def phase(self, name, t0, t1=None):
        self.res["phases"][name] = [t0, t1 or time.monotonic()]

    def error(self, where, what):
        say("ERROR", where, what)
        self.res["errors"].append({"phase": where, "error": str(what), "t": time.monotonic()})

    # ── units and frames ──
    def active(self, unit=None):
        return m4lib.sh("systemctl", "--user", "is-active", unit or self.unit) == "active"

    def wait_first(self, since, timeout=40):
        kind = self.c["first"]
        return self.log.wait(lambda r: r.get("kind") == kind and r.get("t", 0) > since, timeout)

    def start_records(self, since):
        out = {}
        for r in self.log.seen:
            if r.get("t", 0) > since and r.get("kind") in START_KINDS and r["kind"] not in out:
                out[r["kind"]] = r
        return out

    def exec_start(self):
        v = m4lib.unit_prop(self.unit, "ExecMainStartTimestampMonotonic")
        return int(v) / 1e6 if v and v != "0" else None

    def stop_others(self):
        others = [u for u in LAUNCHERS if u != self.unit]
        subprocess.run(["systemctl", "--user", "stop"] + others)

    def start_unit(self):
        t0 = time.monotonic()
        subprocess.run(["systemctl", "--user", "start", self.unit], check=True)
        f = self.wait_first(t0)
        if not f:
            raise RuntimeError(f"{self.unit}: no {self.c['first']} within 40 s")
        return t0, f

    def ensure_idle(self):
        st = self.sup.call("status")
        if st.get("state") != "idle":
            m = self.sup.mark()
            self.sup.call("quit")
            if not self.sup.wait_state("idle", m, 15):
                m = self.sup.mark()
                self.sup.call("force_quit")
                self.sup.wait_state("idle", m, 10)

    def screen_now(self):
        r = self.log.last(lambda r: r.get("kind") == "screen")
        return r and r.get("screen")

    def wait_screen(self, names, since, timeout=2.0):
        return self.log.wait(lambda r: r.get("kind") == "screen" and r.get("t", 0) > since
                             and r.get("screen") in names, timeout)

    # ── pad ──
    def tap(self, name, gap=0.3):
        t = self.pad.tap(name)
        time.sleep(max(0.0, gap - 0.08))
        return t

    def to_library(self):
        home = ("home", None) if self.name == "q" else ("library", None)
        for _ in range(4):
            if self.screen_now() in home:
                break
            self.tap("back", 0.45)
        if self.name == "q":
            self.tap("down", 0.3)  # off the top bar, if it was there; nothing on the row
        return self.screen_now() in home

    def to_top_tile(self):
        if self.name == "q":  # home's row (up is the top bar), the most recently played game first
            self.tap("down", 0.25)
            for _ in range(13):
                self.tap("left", 0.12)
            return
        for _ in range(3):
            self.tap("up", 0.25)
        if self.name != "b":  # A and C: up from the top row is the Add header
            self.tap("down", 0.3)

    def open_page(self):
        self.to_top_tile()
        if self.name == "q":  # A starts it: Game info is first on its Options
            if not self.sup.call("library").get("games"):
                raise RuntimeError("no library game to open Game info on (the row's first tile is a dev cart)")
            self.tap("start", 0.4)
        t = self.tap("confirm", 0.3)
        return self.wait_screen((self.c["page"],), t) is not None

    def open_keyboard(self):
        if self.name == "q":  # All games, home's last tile; Add a game, its last
            self.tap("down", 0.25)
            for _ in range(14):
                self.tap("right", 0.12)
            t = self.tap("confirm", 0.4)
            if not self.wait_screen(("all",), t):
                return False
            for _ in range(8):
                self.tap("down", 0.15)
            for _ in range(6):
                self.tap("right", 0.12)
        elif self.name == "b":  # B's Add is the grid's last tile
            for _ in range(4):
                self.tap("down", 0.15)
            for _ in range(14):
                self.tap("right", 0.12)
            time.sleep(0.2)
        else:
            for _ in range(3):
                self.tap("up", 0.25)
        t = self.tap("confirm", 0.3)
        return self.wait_screen((self.c["kb"],), t) is not None

    # ── phases ──
    def ph_switch(self):
        t0 = time.monotonic()
        self.ensure_idle()
        self.stop_others()
        if self.active():
            subprocess.run(["systemctl", "--user", "stop", self.unit])
        ts, f = self.start_unit()
        self.res["switch"] = {"start_to_first_s": round(f["t"] - ts, 3)}
        time.sleep(10)
        self.phase("switch", t0)

    def ph_start(self):
        t0 = time.monotonic()
        kills = []
        for i in range(5):
            pid0 = m4lib.unit_prop(self.unit, "MainPID")
            # Five starts in a minute is the unit's start limit, and then
            # the reboot unit (milestone 007): these kills are on purpose.
            subprocess.run(["systemctl", "--user", "reset-failed", self.unit])
            tk = time.monotonic()
            subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", self.unit])
            f = self.wait_first(tk)
            if not f:
                self.error("start", f"kill {i}: no {self.c['first']}")
                time.sleep(5)
                continue
            ex = self.exec_start()
            recs = self.start_records(tk)
            kills.append({"kill_to_first_s": round(f["t"] - tk, 3),
                          "exec_to_first_s": round(f["t"] - ex, 3) if ex and ex > tk else None,
                          "kill_to_exec_s": round(ex - tk, 3) if ex and ex > tk else None,
                          "pid_before": pid0, "pid_after": m4lib.unit_prop(self.unit, "MainPID"),
                          "records": {k: round(r["t"] - tk, 3) for k, r in recs.items()}})
            say("kill", i, kills[-1]["kill_to_first_s"])
            time.sleep(5)
        colds = []
        for i in range(3):
            subprocess.run(["systemctl", "--user", "stop", self.unit])
            subprocess.run(["systemctl", "--user", "reset-failed", self.unit])
            time.sleep(1)
            subprocess.run(["sh", "-c", "sync; echo 3 | sudo tee /proc/sys/vm/drop_caches >/dev/null"])
            time.sleep(2)
            ts = time.monotonic()
            subprocess.run(["systemctl", "--user", "start", self.unit])
            f = self.wait_first(ts, 60)
            if not f:
                self.error("start", f"cold {i}: no {self.c['first']}")
                continue
            ex = self.exec_start()
            recs = self.start_records(ts)
            colds.append({"start_to_first_s": round(f["t"] - ts, 3),
                          "exec_to_first_s": round(f["t"] - ex, 3) if ex and ex >= ts else None,
                          "records": {k: round(r["t"] - ts, 3) for k, r in recs.items()}})
            say("cold", i, colds[-1]["start_to_first_s"])
            time.sleep(5)
        k = [x["kill_to_first_s"] for x in kills]
        ke = [x["exec_to_first_s"] for x in kills if x["exec_to_first_s"] is not None]
        c = [x["start_to_first_s"] for x in colds]
        self.res["start"] = {"first_kind": self.c["first"], "kill": kills, "cold": colds,
                             "kill_to_first_s_median": median(k), "kill_to_first_s_range": spread(k),
                             "kill_exec_to_first_s_median": median(ke), "kill_exec_to_first_s_range": spread(ke),
                             "cold_to_first_s_median": median(c), "cold_to_first_s_range": spread(c)}
        self.phase("start", t0)

    def mem(self, label, n=3, gap=5):
        snaps = []
        for i in range(n):
            snaps.append(m4lib.mem_snapshot(self.unit))
            if i < n - 1:
                time.sleep(gap)
        keys = ("rss_kb", "pss_kb", "pss_anon_kb", "pss_file_kb", "pss_shmem_kb", "swap_kb", "processes")
        out = {k: median([s[k] for s in snaps]) for k in keys}
        out["pss_kb_range"] = spread([s["pss_kb"] for s in snaps])
        out["rss_kb_range"] = spread([s["rss_kb"] for s in snaps])
        for k in ("total_memory_kb", "resident_memory_kb", "shared_memory_kb"):
            vals = [s["gpu"].get(k) for s in snaps if s["gpu"].get(k) is not None]
            out["gpu_" + k] = median(vals)
            out["gpu_" + k + "_range"] = spread(vals)
        out["gpu_clients"] = snaps[-1]["gpu"]["clients"]
        out["snapshots"] = snaps
        self.res[label] = out
        say(label, "pss MB", round(out["pss_kb"] / 1024, 1), "rss MB", round(out["rss_kb"] / 1024, 1),
            "gpu MB", out["gpu_total_memory_kb"] and round(out["gpu_total_memory_kb"] / 1024, 1))

    def ph_mem_rest(self):
        t0 = time.monotonic()
        self.ensure_idle()
        time.sleep(20)
        self.mem("mem_rest")
        self.phase("mem_rest", t0)

    def cpu_window(self, label, during=None, seconds=30, splits=3):
        """One window of `seconds`, read every seconds/splits."""
        extra = {"labwc": m4lib.labwc_pid()}
        snaps = [m4lib.cpu_snapshot(self.unit, extra)]
        t0 = snaps[0]["t"]
        step = seconds / splits
        for k in range(1, splits + 1):
            deadline = t0 + k * step
            if during:
                during(deadline)
            left = deadline - time.monotonic()
            if left > 0:
                time.sleep(left)
            snaps.append(m4lib.cpu_snapshot(self.unit, extra))
        whole = m4lib.cpu_delta(snaps[0], snaps[-1])
        parts = [m4lib.cpu_delta(a, b) for a, b in zip(snaps, snaps[1:])]
        for key in ("cpu_pct_of_core", "wakeups_per_s", "gpu_busy_pct"):
            whole[key + "_splits"] = [p[key] for p in parts]
        whole["t"] = [t0, snaps[-1]["t"]]
        self.res.setdefault("cpu", {})[label] = whole
        say("cpu", label, whole["cpu_pct_of_core"], "% core,", whole["wakeups_per_s"], "wakeups/s,",
            whole["gpu_busy_pct"], "% gpu; labwc", whole.get("labwc"))
        return whole

    def ph_cpu(self):
        t0 = time.monotonic()
        self.ensure_idle()
        self.ensure_pad()
        self.to_library()
        self.to_top_tile()
        time.sleep(5)
        self.cpu_window("library_rest")
        time.sleep(1)

        moves = {"n": 0}

        def wiggle(deadline):
            while time.monotonic() + 0.5 < deadline:
                self.tap("right" if moves["n"] % 2 == 0 else "left", 0.5)
                moves["n"] += 1

        ta = time.monotonic()
        self.cpu_window("animating", wiggle)
        self.phase("cpu_animating", ta)
        self.res["cpu"]["animating"]["focus_moves"] = moves["n"]
        time.sleep(4)
        if not self.open_page():
            self.error("cpu", f"game page did not open (screen {self.screen_now()})")
        time.sleep(3)
        self.cpu_window("static_page")
        time.sleep(1)
        self.to_library()
        self.phase("cpu", t0)

    def grim(self, name):
        path = os.path.join(self.out, name + ".png")
        r = subprocess.run(["grim", path], capture_output=True, text=True)
        if r.returncode:
            self.error("shots", f"grim {name}: {r.stderr.strip()}")
        return path

    def ph_shots(self):
        t0 = time.monotonic()
        self.ensure_idle()
        self.ensure_pad()
        self.to_library()
        self.to_top_tile()
        time.sleep(2)
        self.grim("library")
        if self.open_page():
            time.sleep(1.5)
            self.grim("page")
        else:
            self.error("shots", f"game page did not open (screen {self.screen_now()})")
        if self.open_keyboard_from_page():
            time.sleep(1.0)
            self.grim("keyboard")
        self.to_library()
        self.phase("shots", t0)

    def open_keyboard_from_page(self):
        self.to_library()
        time.sleep(0.5)
        ok = self.open_keyboard()
        if not ok:
            self.error("shots", f"keyboard did not open (screen {self.screen_now()})")
        return ok

    def ensure_pad(self):
        if self.pad is None:
            self.pad = m4lib.Pad()
            time.sleep(5)  # the "connected" toast comes and goes

    def close_pad(self):
        if self.pad:
            self.pad.close()
            self.pad = None
            time.sleep(5)

    def ph_browse(self, seconds=300):
        t0 = time.monotonic()
        self.ensure_idle()
        self.ensure_pad()
        self.to_library()
        rng = random.Random(4)
        end = t0 + seconds
        stats = {"rounds": 0, "pages": 0, "keyboards": 0, "page_misses": 0, "kb_misses": 0, "presses": 0}
        presses0 = self.pad_presses()

        def moves(n):
            for _ in range(n):
                if time.monotonic() > end:
                    return
                self.tap(rng.choice(("left", "right", "right", "left", "down", "up")), rng.uniform(0.22, 0.5))

        while time.monotonic() < end:
            stats["rounds"] += 1
            moves(10)
            if time.monotonic() > end:
                break
            if self.open_page():
                stats["pages"] += 1
                for a in ("right", "down", "down", "rb", "up", "left", "down", "up", "left", "right"):
                    self.tap(a, 0.4)
            else:
                stats["page_misses"] += 1
            self.to_library()
            moves(6)
            if time.monotonic() > end:
                break
            if self.open_keyboard():
                stats["keyboards"] += 1
                # Rows 0 to 3 only: up from row 0 is the field, where A
                # submits, and row 5 has Add game.
                for a in ("right", "right", "right", "confirm", "down", "right", "confirm", "down", "confirm",
                          "left", "confirm", "down", "confirm", "y", "confirm", "y", "x", "x", "x", "x", "x",
                          "up", "up", "up", "lb", "rb"):
                    self.tap(a, 0.3)
            else:
                stats["kb_misses"] += 1
            self.to_library()
        self.to_library()
        stats["presses"] = self.pad_presses() - presses0
        stats["seconds"] = round(time.monotonic() - t0, 1)
        self.res["browse"] = stats
        self.phase("browse", t0)
        say("browse", stats)
        time.sleep(10)
        self.mem("mem_after_browse")

    def pad_presses(self):
        self.log.poll()
        return sum(1 for r in self.log.seen if r.get("kind") == "pad_button")

    def launch(self, cart, args=()):
        m = self.sup.mark()
        r = self.sup.call("launch", cart=cart, args=list(args))
        if not r.get("ok"):
            return None, r
        ev = self.sup.wait_state("running", m, 40)
        if not ev:
            return None, {"error": "never running"}
        rec = self.events.wait(lambda e: e.get("kind") == "launch" and e.get("cart") == cart
                               and e.get("t", 0) >= m and e.get("pid") == r.get("pid"), 5)
        return rec, r

    def quit_game(self):
        m = self.sup.mark()
        self.sup.call("quit")
        if not self.sup.wait_state("idle", m, 15):
            self.ensure_idle()

    def ph_hidden(self):
        t0 = time.monotonic()
        self.close_pad()
        self.ensure_idle()
        rec, r = self.launch("probe.wasc")
        if not rec:
            self.error("hidden", f"probe did not start: {r}")
            return
        time.sleep(3)
        w = self.cpu_window("hidden_probe")
        frames = bench.read_frames(rec["frames"])
        win = [f for f in frames if w["t"][0] <= f[1] <= w["t"][1]]
        w["probe_fps"] = round((len(win) - 1) / (win[-1][1] - win[0][1]), 2) if len(win) > 2 else None
        self.quit_game()
        self.phase("hidden", t0)
        time.sleep(3)

    def ph_home(self, cycles=20):
        t0 = time.monotonic()
        self.close_pad()
        self.ensure_idle()
        cmd = [sys.executable, os.path.join(HOME, "couchmix-spike", "bench", "couchmix_bench.py"), "checks",
               "--pad", "uinput", "--only", "home_resume_coop", "--cycles", str(cycles)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        with open(os.path.join(self.out, "home-bench.log"), "w") as f:
            f.write(p.stdout + p.stderr)
        m = re.search(r"written to (\S+)", p.stdout)
        out = {"exit": p.returncode, "cycles": cycles}
        if m:
            with open(os.path.join(m.group(1), "summary.json")) as f:
                data = json.load(f)["data"]["home_resume_coop"]
            out.update(data)
            out["bench_dir"] = m.group(1)
            # Per-cycle numbers, as the bench measures them.
            out["from_logs"] = self.home_detail(t0)
        else:
            self.error("home", f"bench output: {p.stdout[-500:]} {p.stderr[-500:]}")
        self.res["home"] = out
        self.phase("home", t0)
        say("home", out.get("metrics"), {k: v for k, v in out.get("from_logs", {}).items() if k != "cycles"})
        time.sleep(3)

    def home_detail(self, since):
        """Per cycle, from the logs: couchmix-input's Home press (state
        running) to the launcher's painted {paused}, and its confirm press
        in the menu to the probe's next frame. The bench times from its
        uinput write, about a millisecond earlier, and reports only p95."""
        self.log.poll()
        self.input.poll()
        recs = [r for r in self.log.seen if r.get("t", 0) > since]
        ins = [r for r in self.input.seen if r.get("t", 0) > since]
        painted = [r for r in recs if r.get("kind") == "painted" and r.get("state") == "paused"]
        launch = self.events.last(lambda e: e.get("kind") == "launch" and e.get("cart") == "probe.wasc"
                                  and e.get("t", 0) > since)
        frames = bench.read_frames(launch["frames"]) if launch else []
        homes = [r for r in ins if r.get("kind") == "home_press" and r.get("state") == "running"]
        out = []
        for i, h in enumerate(homes):
            nxt = homes[i + 1]["t"] if i + 1 < len(homes) else float("inf")
            p = next((r for r in painted if h["t"] < r["t"] < nxt), None)
            c = next((r for r in ins if r.get("kind") == "press" and r.get("action") == "confirm"
                      and h["t"] < r["t"] < nxt), None)
            f = next((fr for fr in frames if c and fr[1] > c["t"]), None)
            out.append({"home_to_painted_s": round(p["t"] - h["t"], 4) if p else None,
                        "confirm_to_frame_s": round(f[1] - c["t"], 4) if f else None})
        hp = [x["home_to_painted_s"] for x in out if x["home_to_painted_s"] is not None]
        rf = [x["confirm_to_frame_s"] for x in out if x["confirm_to_frame_s"] is not None]
        return {"cycles": out, "home_to_painted_s_median": median(hp), "home_to_painted_s_range": spread(hp),
                "home_to_painted_s_p95": bench.pct(hp, 95),
                "resume_to_frame_s_median": median(rf), "resume_to_frame_s_range": spread(rf),
                "resume_to_frame_s_p95": bench.pct(rf, 95)}

    def game_run(self, cart, seconds=15, skip=3):
        self.ensure_idle()
        rec, r = self.launch(cart, ["--uncapped"])
        if not rec:
            self.ensure_idle()  # it may be running without its record found: not left in front
            return {"error": str(r)}
        up = self.active()
        a = m4lib.cpu_snapshot(self.unit) if up else None
        time.sleep(skip + seconds)
        b = m4lib.cpu_snapshot(self.unit) if up else None
        self.quit_game()
        st = bench.frame_stats(bench.read_frames(rec["frames"]), skip_s=skip) or {"error": "no frames"}
        if a and b:
            d = m4lib.cpu_delta(a, b)
            st["launcher_cpu_pct_of_core"] = d["cpu_pct_of_core"]
            st["launcher_wakeups_per_s"] = d["wakeups_per_s"]
            st["launcher_gpu_busy_pct"] = d["gpu_busy_pct"]
        st["temp_c"] = m4lib.pi_temp()
        st["throttled"] = m4lib.pi_throttled()
        time.sleep(2)
        return st

    def ph_games(self, rounds=3):
        t0 = time.monotonic()
        self.close_pad()
        runs = {c: {"hidden": [], "stopped": []} for c in CARTS}
        for i in range(rounds):
            for cond in ("hidden", "stopped"):
                if cond == "stopped":
                    subprocess.run(["systemctl", "--user", "stop", self.unit])
                    time.sleep(2)
                elif not self.active():
                    self.start_unit()
                    time.sleep(8)
                for cart in CARTS:
                    st = self.game_run(cart)
                    st["round"] = i
                    runs[cart][cond].append(st)
                    say("game", cart, cond, i, st.get("fps"), st.get("error", ""))
                    self.res["games"] = {"runs": runs}
                    self.save()
            if not self.active():
                self.start_unit()
                time.sleep(8)
        summary = {}
        for cart, conds in runs.items():
            s = {}
            for cond, rs in conds.items():
                fps = [x["fps"] for x in rs if x.get("fps")]
                s[cond + "_fps_median"] = median(fps)
                s[cond + "_fps_range"] = spread(fps)
                s[cond + "_fps"] = fps
            if s.get("hidden_fps_median") and s.get("stopped_fps_median"):
                s["cost_pct"] = round(100 * (1 - s["hidden_fps_median"] / s["stopped_fps_median"]), 2)
            cpu = [x["launcher_cpu_pct_of_core"] for x in conds["hidden"] if x.get("launcher_cpu_pct_of_core") is not None]
            s["launcher_cpu_pct_of_core_hidden_median"] = median(cpu)
            wk = [x["launcher_wakeups_per_s"] for x in conds["hidden"] if x.get("launcher_wakeups_per_s") is not None]
            s["launcher_wakeups_per_s_hidden_median"] = median(wk)
            summary[cart] = s
        self.res["games"] = {"runs": runs, "summary": summary}
        self.phase("games", t0)
        say("games", json.dumps(summary))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("candidate", choices=sorted(CANDIDATES))
    p.add_argument("--phases", default=",".join(PHASES))
    p.add_argument("--out", default=None, help="default: <out-root>/<candidate>")
    p.add_argument("--out-root", default=os.path.join(HOME, "couchmix", "m4m"))
    p.add_argument("--browse-seconds", type=float, default=300)
    p.add_argument("--home-cycles", type=int, default=20)
    p.add_argument("--game-rounds", type=int, default=3)
    a = p.parse_args()
    out = a.out or os.path.join(a.out_root, a.candidate)
    run = Run(a.candidate, out)
    run.res.setdefault("env", {})
    run.res["env"].update(temp_c_start=m4lib.pi_temp(), throttled_start=m4lib.pi_throttled(),
                          kernel=m4lib.sh("uname", "-r"))
    phases = [x for x in a.phases.split(",") if x]
    for ph in phases:
        if ph not in PHASES:
            raise SystemExit(f"unknown phase {ph}")
    if "switch" not in phases and not run.active():
        phases.insert(0, "switch")
    try:
        for ph in phases:
            say("==", ph)
            fn = getattr(run, "ph_" + ph)
            try:
                if ph == "browse":
                    fn(a.browse_seconds)
                elif ph == "home":
                    fn(a.home_cycles)
                elif ph == "games":
                    fn(a.game_rounds)
                else:
                    fn()
            except Exception as e:  # noqa: BLE001 -- note it, go on to the next phase
                import traceback
                traceback.print_exc()
                run.error(ph, f"{type(e).__name__}: {e}")
                try:
                    run.ensure_idle()
                except Exception:  # noqa: BLE001
                    pass
            run.save()
    finally:
        run.close_pad()
        run.res["env"].update(temp_c_end=m4lib.pi_temp(), throttled_end=m4lib.pi_throttled())
        run.save()
        say("done", out)


if __name__ == "__main__":
    main()
