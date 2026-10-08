#!/usr/bin/env python3
"""Milestone 001 checks, run against a live supervisor and launcher.

  couchmix_bench.py checks [--pad uinput|none] [--only name,name]
  couchmix_bench.py perf --cart blocks4-wat.wasc --cart hello_gl.wasc
  couchmix_bench.py perf-file runs/xyz.frames          (analyze any frames file)
  couchmix_bench.py audio [--pause-mode sigstop|coop]

Writes <results>/bench-<time>/summary.{json,md}. Timestamps everywhere are
CLOCK_MONOTONIC, shared by the supervisor, launcher, runner, and this script.

All but perf-file wait while someone else holds the Pi's claim
(pi/claim.py): --who is yours, --no-wait gives up (exit 75).
"""

import argparse
import array
import http.server
import io
import json
import re
import os
import random
import shutil
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
import wave
import zipfile
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "pi"))
import claim  # noqa: E402  (pi/claim.py: who's using the Pi)

# ─── supervisor client ────────────────────────────────────────────────────


class Sup:
    def __init__(self, path, timeout=20):
        self.path = path
        self.connect(timeout)

    def connect(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(self.path)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.events = []
        self.replies = []
        self.cv = threading.Condition()
        threading.Thread(target=self._read, args=(self.sock,), daemon=True).start()

    def _read(self, sock):
        buf = b""
        while True:
            try:
                data = sock.recv(65536)
            except OSError:
                data = b""
            if not data:
                with self.cv:
                    self.events.append({"event": "disconnected", "t_recv": time.monotonic()})
                    self.cv.notify_all()
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                msg = json.loads(line)
                msg["t_recv"] = time.monotonic()
                with self.cv:
                    (self.replies if "reply_to" in msg else self.events).append(msg)
                    self.cv.notify_all()

    def call(self, cmd, timeout=5, **kw):
        msg = {"cmd": cmd, "t": time.monotonic(), **kw}
        with self.cv:
            n = len(self.replies)
        self.sock.sendall((json.dumps(msg) + "\n").encode())
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for r in self.replies[n:]:
                    if r["reply_to"] == cmd:
                        return r
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"no reply to {cmd}")
                self.cv.wait(left)

    def mark(self):
        with self.cv:
            return len(self.events)

    def wait(self, pred, since, timeout):
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for e in self.events[since:]:
                    if pred(e):
                        return e
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)

    def wait_state(self, state, since, timeout=15):
        return self.wait(lambda e: e.get("event") == "state" and e.get("state") == state, since, timeout)

    def wait_terminated(self, since, timeout=30):
        return self.wait(lambda e: e.get("event") in ("terminated", "disconnected"), since, timeout)


# ─── virtual gamepad ──────────────────────────────────────────────────────


class Pad:
    """A uinput clone of a wired Xbox 360 pad (xpad layout), which SDL maps."""

    def __init__(self, phys="couchmix-bench/pad0", settle=1.5):
        from evdev import AbsInfo, UInput, ecodes as e
        self.key = phys  # the runner and launcher key a uinput pad by phys
        self.e = e
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        trig = AbsInfo(0, 0, 255, 0, 0, 0)
        hat = AbsInfo(0, -1, 1, 0, 0, 0)
        caps = {
            e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y, e.BTN_TL, e.BTN_TR, e.BTN_SELECT,
                       e.BTN_START, e.BTN_MODE, e.BTN_THUMBL, e.BTN_THUMBR],
            e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_Z, trig), (e.ABS_RX, stick),
                       (e.ABS_RY, stick), (e.ABS_RZ, trig), (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)],
        }
        self.ui = UInput(caps, name="Microsoft X-Box 360 pad", vendor=0x045E, product=0x028E,
                         version=0x110, bustype=e.BUS_USB, phys=phys)
        self.keys = {"a": e.BTN_A, "b": e.BTN_B, "x": e.BTN_X, "y": e.BTN_Y, "home": e.BTN_MODE,
                     "start": e.BTN_START, "select": e.BTN_SELECT, "lb": e.BTN_TL, "rb": e.BTN_TR,
                     "ls": e.BTN_THUMBL, "rs": e.BTN_THUMBR}
        time.sleep(settle)  # let SDL in both processes notice the new device

    def close(self):
        self.ui.close()

    def set(self, name, value):
        e = self.e
        if name in ("up", "down"):
            self.ui.write(e.EV_ABS, e.ABS_HAT0Y, (-1 if name == "up" else 1) if value else 0)
        elif name in ("left", "right"):
            self.ui.write(e.EV_ABS, e.ABS_HAT0X, (-1 if name == "left" else 1) if value else 0)
        elif name in ("lstick_left", "lstick_right", "lstick_up", "lstick_down"):
            axis = e.ABS_X if name in ("lstick_left", "lstick_right") else e.ABS_Y
            full = -32767 if name in ("lstick_left", "lstick_up") else 32767
            self.ui.write(e.EV_ABS, axis, full if value else 0)
        elif name in ("rstick_left", "rstick_right", "rstick_up", "rstick_down"):
            axis = e.ABS_RX if name in ("rstick_left", "rstick_right") else e.ABS_RY
            full = -32767 if name in ("rstick_left", "rstick_up") else 32767
            self.ui.write(e.EV_ABS, axis, full if value else 0)
        elif name in ("lt", "rt"):
            self.ui.write(e.EV_ABS, e.ABS_Z if name == "lt" else e.ABS_RZ, 255 if value else 0)
        else:
            self.ui.write(e.EV_KEY, self.keys[name], 1 if value else 0)
        self.ui.syn()

    def down(self, name):
        t = time.monotonic()
        self.set(name, True)
        return t

    def up(self, name):
        self.set(name, False)

    def tap(self, name, hold=0.08):
        t = self.down(name)
        time.sleep(hold)
        self.up(name)
        return t


# ─── log access ───────────────────────────────────────────────────────────


def _read_records(path, since, start, out):
    try:
        with open(path) as f:
            if start <= os.fstat(f.fileno()).st_size:
                f.seek(start)
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("t", 0) >= since:
                    out.append(r)
    except OSError:
        pass


def read_jsonl(path, since=0.0, start=0, inode=None):
    """Records with t >= since that were written after byte offset start of
    the file whose inode is given. The logs rotate by size (path.1 holds
    the ones before path): if the file was rotated since, the rest of it is
    in path.1, and path is read from the top. So is a file shorter than
    start: it was replaced, and ext4 and overlayfs hand a freed inode to
    the next file at once, so the inode alone doesn't show it."""
    out = []
    try:
        cur = os.stat(path).st_ino
    except OSError:
        cur = None
    if inode is None or cur == inode:
        _read_records(path, since, start, out)
        return out
    try:
        if os.stat(path + ".1").st_ino == inode:
            _read_records(path + ".1", since, start, out)
    except OSError:
        pass
    _read_records(path, since, 0, out)
    return out


class Log:
    """A JSON-lines log the services append to, read from where it ended
    when the bench started. Its timestamps are CLOCK_MONOTONIC, which starts
    again at every boot: after a reboot, the earlier boots' records have
    larger timestamps than this run's, and a "since" alone would take them
    for this run's."""

    def __init__(self, path):
        self.path = path
        try:
            st = os.stat(path)
            self.start, self.inode = st.st_size, st.st_ino
        except OSError:
            self.start, self.inode = 0, None

    def read(self, since=0.0):
        return read_jsonl(self.path, since, self.start, self.inode)

    def recent(self, nbytes=2 << 20):
        """The last records, from before the bench started too: what state
        a service was left in (the screen asleep, say). File order, not
        timestamps, says which came last."""
        try:
            size = os.stat(self.path).st_size
        except OSError:
            return []
        out = []
        _read_records(self.path, float("-inf"), max(0, size - nbytes), out)
        return out


def read_frames(path):
    """Frames as (frame, seconds). Reads the supervisor's "frame us" files and
    the runner's raw heartbeat ("F frame us"; other kinds are skipped)."""
    out = []
    try:
        with open(path) as f:
            for line in f:
                p = line.split()
                if len(p) == 3 and p[0] == "F":
                    p = p[1:]
                if len(p) == 2 and p[0].isdigit():
                    out.append((int(p[0]), int(p[1]) / 1e6))
    except OSError:
        pass
    return out


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, int(round(p / 100 * (len(xs) - 1)))))
    return xs[k]


def ms(x):
    return None if x is None else round(x * 1000, 1)


class Ctx:
    def __init__(self, args):
        self.args = args
        self.res = args.results
        self.out_dir = os.path.join(self.res, "bench-" + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(self.out_dir, exist_ok=True)
        self.sup_log = Log(os.path.join(self.res, "events.jsonl"))
        self.launcher_log = Log(os.path.join(self.res, "launcher.jsonl"))
        self.sup = Sup(args.socket)
        self.pad = None
        if args.pad == "uinput":
            self.pad = Pad()
        self.results = []

    def sup_events(self, since=0.0):
        return self.sup_log.read(since)

    def launcher_events(self, since=0.0):
        return self.launcher_log.read(since)

    def qt_launcher(self):
        """Whether the running launcher is the Qt one: its start record has a
        platform. It started before the bench, most likely, so this reads
        the whole log, and takes the last start in file order (timestamps
        restart at every boot)."""
        starts = [e for e in read_jsonl(self.launcher_log.path)
                  if e["kind"] == "launcher_start"]
        return bool(starts) and "platform" in starts[-1]

    def launcher_ready(self, timeout=20.0):
        """Wait for the Qt launcher's first frame with its screens on it,
        since it last started. The sim starts the launcher with the bench,
        and a launch that beats that first frame leaves it all to be drawn
        from cold by the first Home (about 0.2 s of software rendering in
        the sim), which isn't the Home latency the checks measure. On the
        Pi the launcher has long been up. Returns the record, or None (the
        stand-in, or it never came)."""
        deadline = time.monotonic() + timeout
        while True:
            # In file order: timestamps start again at every boot.
            recs = read_jsonl(self.launcher_log.path)
            at = max((i for i, e in enumerate(recs) if e["kind"] == "launcher_start"), default=None)
            if at is not None and "platform" not in recs[at]:
                return None
            if at is not None:
                hit = next((e for e in recs[at:] if e["kind"] == "first_content"), None)
                if hit:
                    return hit
            elif recs:
                return None  # rotated past its start: nothing to wait for
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)

    def last_launch(self):
        ls = [e for e in self.sup_events() if e["kind"] == "launch"]
        return ls[-1] if ls else None

    def wait_launcher(self, kind, since, timeout=3.0, **match):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.launcher_events(since):
                if e["kind"] == kind and all(e.get(k) == v for k, v in match.items()):
                    return e
            time.sleep(0.02)
        return None

    def active(self, app_id):
        return self.toplevel(f"app_id:{app_id}", "state:active")

    def toplevel(self, *match):
        """Is there a window that matches (wlrctl's criteria)? None without wlrctl."""
        if not shutil.which("wlrctl"):
            return None
        r = subprocess.run(["wlrctl", "toplevel", "find", *match], capture_output=True)
        return r.returncode == 0

    def screenshot(self, name):
        if shutil.which("grim") and self.args.screenshots:
            subprocess.run(["grim", os.path.join(self.out_dir, name + ".png")], capture_output=True)

    def systemd(self):
        if not shutil.which("systemctl"):
            return False
        r = subprocess.run(["systemctl", "--user", "is-active", "couchmix-supervisor.service"],
                           capture_output=True, text=True)
        return r.stdout.strip() == "active"

    # ── common actions ──
    def launch(self, cart, args=(), want="running", timeout=20):
        # The failure count is on disk (milestone 011): hang and oom fail on
        # purpose every run, and three runs would block their carts. The
        # checks of the count itself launch with the bare command.
        self.sup.call("reset_failures", cart=cart)
        m = self.sup.mark()
        r = self.sup.call("launch", cart=cart, args=list(args))
        if not r.get("ok"):
            return r, None
        ev = self.sup.wait_state(want, m, timeout)
        return r, ev

    def press_home(self):
        if self.pad:
            return self.pad.tap("home")
        t = time.monotonic()
        self.sup.call("home", t=t)
        return t

    def ensure_idle(self):
        st = self.sup.call("status")
        if st.get("state") != "idle":
            m = self.sup.mark()
            self.sup.call("force_quit")
            self.sup.wait_state("idle", m, 10)


# ─── scenarios ────────────────────────────────────────────────────────────


def sc_home_resume(ctx, mode):
    """Home and Resume latency over N cycles, and no frames while paused.
    Home suspends the game and the launcher paints its home screen, the
    game's tile first and focused (milestone 014; the stand-in paints its
    Home menu, on Resume): A resumes it either way. Without a pad, Home and
    Resume go through the supervisor's socket. The metric names are the
    ones the bench has used since milestone 004 ("menu" is home now)."""
    a = ctx.args
    ctx.ensure_idle()
    ctx.sup.call("set_pause_mode", mode=mode)
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(1.0)
    home_focus, home_painted, home_sup, resume_frame, frames_while_paused = [], [], [], [], 0
    active_ok = True
    frames_path = ctx.last_launch()["frames"]
    for i in range(a.cycles):
        m = ctx.sup.mark()
        t_home = ctx.press_home()
        if not ctx.sup.wait_state("paused", m, 3):
            return {"passed": False, "error": f"cycle {i}: never paused"}
        f = ctx.wait_launcher("focus_gained", t_home)
        p = ctx.wait_launcher("painted", t_home, state="paused")
        done = [e for e in ctx.sup_events(t_home) if e["kind"] == "home_done"]
        if f:
            home_focus.append(f["t"] - t_home)
        if p:
            home_painted.append(p["t"] - t_home)
        if done:
            home_sup.append(done[-1]["t"] - t_home)
        if ctx.active("couchmix-launcher") is False:
            active_ok = False
        if i == 0:
            ctx.screenshot(f"{mode}-paused")
        time.sleep(0.5)
        t_pause_end = time.monotonic()
        m = ctx.sup.mark()
        if ctx.pad:
            t_res = ctx.pad.tap("a")  # the suspended game's tile (the stand-in: Resume, first on its menu)
        else:
            t_res = time.monotonic()
            ctx.sup.call("resume", t=t_res)
        ctx.sup.wait_state("running", m, 3)
        frames = []
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            frames = [fr for fr in read_frames(frames_path) if fr[1] > t_res]
            if frames:
                break
            time.sleep(0.02)
        if frames:
            resume_frame.append(frames[0][1] - t_res)
        # Count from when the pause took effect: the runner's own "suspended"
        # report (cooperative) or the supervisor's SIGSTOP. A frame already
        # in flight may finish after the Home press; that one is fair.
        evs = ctx.sup_events(t_home)
        took = [e["runner_us"] / 1e6 for e in evs if e["kind"] == "runner_suspended"] or \
               [e["t"] for e in evs if e["kind"] == "pause"]
        start = took[0] if took else t_home
        frames_while_paused += len([fr for fr in read_frames(frames_path)
                                    if start + 0.005 < fr[1] < t_pause_end])
        if ctx.active("couchmix-game") is False:
            active_ok = False
        if i == 0:
            ctx.screenshot(f"{mode}-resumed")
        time.sleep(0.5)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    limit, home_limit = a.latency_limit, a.home_limit
    metrics = {
        "cycles": a.cycles,
        "home_to_supervisor_ms_p50": ms(pct(home_sup, 50)),
        "home_to_launcher_focus_ms_p50": ms(pct(home_focus, 50)),
        "home_to_launcher_focus_ms_p95": ms(pct(home_focus, 95)),
        "home_to_menu_painted_ms_p95": ms(pct(home_painted, 95)),
        "resume_to_game_frame_ms_p50": ms(pct(resume_frame, 50)),
        "resume_to_game_frame_ms_p95": ms(pct(resume_frame, 95)),
        "frames_rendered_while_paused": frames_while_paused,
        "focus_followed": active_ok,
    }
    # Focus events need a keyboard in the seat, which a couch setup may not
    # have; the paused menu being painted is the dependable signal. Held to
    # milestone 004's 100 ms: milestone 007's gate went to 146 ms on the Pi
    # and still passed the 200 ms limit.
    worst_home = pct(home_painted, 95)
    passed = (worst_home is not None and worst_home < home_limit
              and pct(resume_frame, 95) is not None and pct(resume_frame, 95) < limit
              and frames_while_paused == 0 and active_ok is not False)
    return {"passed": passed, "metrics": metrics}


def sc_stale_input(ctx, mode):
    """Buttons pressed on the home screen over the suspended game (the
    stand-in's Home menu) must not reach the game after Resume. Up and then
    down: to the top bar and back to the game's tile (on the stand-in's
    menu, round to its last item and back to Resume)."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    ctx.ensure_idle()
    ctx.sup.call("set_pause_mode", mode=mode)
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    pad = ctx.pad
    time.sleep(1.0)
    frames_path = ctx.last_launch()["frames"]
    log_path = ctx.last_launch()["log"]
    m = ctx.sup.mark()
    pad.tap("home")
    ctx.sup.wait_state("paused", m, 3)
    time.sleep(0.2)
    last_frame = read_frames(frames_path)[-1][0]
    # Input on the screens while the game is paused.
    for b in ("x", "y", "up", "down"):
        pad.tap(b)
        time.sleep(0.15)
    # A on the game (Resume on the stand-in), held across the resume.
    m = ctx.sup.mark()
    pad.down("a")
    ctx.sup.wait_state("running", m, 3)
    time.sleep(0.4)
    pad.up("a")
    time.sleep(0.6)
    pad.tap("b")  # the first deliberate in-game press
    time.sleep(0.5)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    edges = []
    for line in open(log_path, errors="replace"):
        if "probe: edge" not in line:
            continue
        kv = dict(p.split("=", 1) for p in line.split() if "=" in p)
        edges.append({"pad": int(kv["pad"]), "frame": int(kv["frame"]),
                      "buttons": int(kv["buttons"], 16), "was": int(kv["was"], 16)})
    after = [e for e in edges if e["frame"] > last_frame]
    stale = []
    for e in after:
        if e["buttons"] & 0x2:  # B: the deliberate press
            break
        stale.append(e)
    return {"passed": not stale, "metrics": {"stale_edges": len(stale), "stale": stale[:8],
                                             "edges_after_resume": len(after)}}


def sc_home_library_resume(ctx):
    """Since milestone 014 Home shows home itself, the game suspended,
    first and focused: browse along the row and back, and A on the game's
    tile resumes it (its resume_press says "tile"). No frames while home is
    up; the game plays on after. The stand-in keeps its Browse library on
    the Home menu, which this no longer drives: skipped."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher (milestone 014's home; the stand-in keeps the old Home menu)"}
    ctx.ensure_idle()
    ctx.sup.call("set_pause_mode", mode="coop")
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(1.0)
    frames_path = ctx.last_launch()["frames"]
    m = ctx.sup.mark()
    t_home = ctx.pad.tap("home")
    if not ctx.sup.wait_state("paused", m, 3):
        return {"passed": False, "error": "never paused"}
    painted = ctx.wait_launcher("painted", t_home, state="paused")
    time.sleep(0.3)
    for b in ("right", "right", "left", "left"):
        ctx.pad.tap(b)
        time.sleep(0.2)
    moves = [e["to"] for e in ctx.launcher_events(t_home)
             if e["kind"] == "focus_moved" and e.get("screen") == "home"]
    ctx.screenshot("home-over-suspended-game")
    m = ctx.sup.mark()
    t_res = ctx.pad.tap("a")  # the suspended game's tile, first
    resumed = ctx.sup.wait_state("running", m, 3)
    frames = []
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and not frames:
        frames = [fr for fr in read_frames(frames_path) if fr[1] > t_res]
        time.sleep(0.02)
    evs = ctx.sup_events(t_home)
    took = [e["runner_us"] / 1e6 for e in evs if e["kind"] == "runner_suspended"]
    start = took[0] if took else t_home
    while_paused = len([fr for fr in read_frames(frames_path) if start + 0.005 < fr[1] < t_res])
    press = ctx.wait_launcher("resume_press", t_home, timeout=1)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    # The row may be short (the probe and one more): right stops at its end.
    ok = (painted and moves and moves[-1] == 0 and resumed and frames and while_paused == 0 and press
          and press.get("source") == "tile")
    return {"passed": bool(ok), "metrics": {
        "home_painted_ms": ms(painted and painted["t"] - t_home), "focus": moves,
        "resumed_from": press and press.get("source"),
        "resume_to_game_frame_ms": ms(frames[0][1] - t_res if frames else None),
        "frames_while_paused": while_paused, "game_active": ctx.active("couchmix-game")}}


def sc_options_close(ctx):
    """Close game (milestone 014): Home suspends the game; Options (Start)
    on its tile opens its menu, Close game first; A on it quits the game
    (the supervisor's Quit, which saves) and home shows again, idle. A Home
    at once after it, which couchmix-input sends as a resume while the game
    is still paused, doesn't bring the closing game back in front (the
    supervisor refuses it: milestone 014's review); if the game has gone
    by then, Home is nothing."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher (the stand-in keeps the old Home menu)"}
    ctx.ensure_idle()
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(1.0)
    m = ctx.sup.mark()
    t_home = ctx.pad.tap("home")
    if not ctx.sup.wait_state("paused", m, 3):
        return {"passed": False, "error": "never paused"}
    ctx.wait_launcher("painted", t_home, state="paused")
    time.sleep(0.3)
    t = ctx.pad.tap("start")
    opened = ctx.wait_launcher("options_open", t, timeout=2)
    time.sleep(0.3)
    ctx.screenshot("options-on-suspended-game")
    m = ctx.sup.mark()
    t_close = ctx.pad.tap("a")  # Close game, first on the suspended game's menu
    ctx.pad.tap("home")
    chose = ctx.wait_launcher("options_choose", t_close, timeout=2)
    term = ctx.sup.wait_terminated(m, 15)
    idle = ctx.sup.wait_state("idle", m, 5)
    painted = ctx.wait_launcher("painted", t_close, timeout=3, state="idle")
    with ctx.sup.cv:
        states = [e.get("state") for e in ctx.sup.events[m:] if e.get("event") == "state"]
    ok = (opened and chose and chose.get("cmd") == "close" and term and term.get("reason") == "quit"
          and idle and painted and "running" not in states)
    return {"passed": bool(ok), "metrics": {
        "options": bool(opened), "chose": chose and chose.get("cmd"), "reason": term and term.get("reason"),
        "states_after_close": states,
        "close_to_idle_ms": ms(idle and idle["t_recv"] - t_close),
        "home_painted_after_ms": ms(painted and painted["t"] - t_close),
        "launcher_active": ctx.active("couchmix-launcher")}}


def sc_background_input(ctx):
    """The launcher sees the Home button while the game has focus."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    ctx.ensure_idle()
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(1.0)
    got = 0
    trace = []
    for _ in range(5):
        m = ctx.sup.mark()
        t = ctx.pad.tap("home")
        p = ctx.sup.wait_state("paused", m, 2)
        if p:
            got += 1
        hit = ctx.wait_launcher("pad_button", t, timeout=1)
        # SDL's GameController layer holds Guide "down" for 250 ms after
        # release and drops a new press inside that window.
        time.sleep(0.4)
        m = ctx.sup.mark()
        t2 = ctx.pad.tap("home")  # Home again resumes
        r = ctx.sup.wait_state("running", m, 2)
        trace.append([round(p["t_recv"] - t, 3) if p else None, round(r["t_recv"] - t2, 3) if r else None])
        time.sleep(0.4)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    return {"passed": got == 5, "metrics": {"home_presses_seen": got, "of": 5, "trace_s": trace,
                                            "launcher_saw_it_unfocused": bool(hit and hit.get("focused") is False)}}


def sc_paused_not_hung(ctx, mode):
    """A paused game outlives the heartbeat deadline without being killed."""
    ctx.ensure_idle()
    ctx.sup.call("set_pause_mode", mode=mode)
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(0.5)
    m = ctx.sup.mark()
    ctx.press_home()
    ctx.sup.wait_state("paused", m, 3)
    time.sleep(ctx.args.heartbeat_deadline + 1.5)
    st = ctx.sup.call("status")
    m = ctx.sup.mark()
    ctx.sup.call("resume")
    resumed = ctx.sup.wait_state("running", m, 3)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    term = ctx.sup.wait_terminated(m, 10)
    ok = st.get("state") == "paused" and resumed is not None and term and term.get("reason") == "quit"
    return {"passed": bool(ok), "metrics": {"state_after_wait": st.get("state"),
                                            "quit_reason": term and term.get("reason")}}


def sc_quit(ctx):
    """Quit to library: SIGTERM, the runner exits cleanly, the scope is gone."""
    ctx.ensure_idle()
    ctx.launch("probe.wasc")
    time.sleep(0.5)
    unit = ctx.last_launch().get("unit")
    m = ctx.sup.mark()
    t = time.monotonic()
    ctx.sup.call("quit")
    term = ctx.sup.wait_terminated(m, 10)
    idle = ctx.sup.wait_state("idle", m, 5)
    scope_gone = None
    if unit:
        r = subprocess.run(["systemctl", "--user", "is-active", unit + ".scope"],
                           capture_output=True, text=True)
        scope_gone = r.stdout.strip() != "active"
    log = open(ctx.last_launch()["log"], errors="replace").read()
    ok = term and term.get("reason") == "quit" and idle and scope_gone is not False
    return {"passed": bool(ok), "metrics": {"reason": term and term.get("reason"),
                                            "quit_ms": ms(idle and idle["t_recv"] - t),
                                            "clean_shutdown_logged": "shutting down" in log,
                                            "scope_gone": scope_gone,
                                            "launcher_active": ctx.active("couchmix-launcher")}}


def sc_launch_progress(ctx):
    """The Qt launcher's starting screen. A fast cart (probe) gets none: the
    launcher freezes behind it on the clear frame it drew before the
    launch. A slow one (zz-slow, a billion steps in wc_init) gets it from a
    second in until its first frame. Either way the game's window maps
    below the launcher's (the labwc rule) and the supervisor raises it once
    the launcher, frozen on a clear frame, says "cleared" (hold_raise): so
    Home later raises nothing stale, and no frame of the launcher's up to
    that clear one is drawn under the game, which stalls Qt 100 ms a frame
    (the launcher logs those as slow_swap). Fails on a freeze after the
    game is in front, or a slow swap before the freeze. In front is the
    raise; without a hold, the first frame (labwc raises a new window as
    it maps, and the rule only lowers games). The raise is the
    supervisor's wlrctl focus, which has to succeed: labwc raises a window
    it activates. The game being active proves nothing here, as it has
    the keyboard from its map on, below the launcher, and a clear
    launcher over it looks the same as none. The stand-in has no starting
    screen: skipped."""
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher (the stand-in has no starting screen)"}
    ctx.ensure_idle()
    time.sleep(1.0)  # the last check's game gone, the library drawn again

    def run(cart, after=None):
        if after is not None:  # the library on screen again first, as when someone chooses Play
            ctx.wait_launcher("painted", after, timeout=3, state="idle")
        m = ctx.sup.mark()
        t = time.monotonic()
        r = ctx.sup.call("launch", cart=cart)
        if not r.get("ok"):
            return {"error": f"{cart} did not start: {r}"}, False, [], None, t
        running = ctx.sup.wait_state("running", m, 30)
        time.sleep(0.8)  # past the supervisor's --raise-hold
        evs = ctx.launcher_events(t)
        kinds = lambda k: [e for e in evs if e["kind"] == k]  # noqa: E731
        shown, frozen = kinds("launch_shown"), kinds("frozen")
        # The freeze that counts comes after the starting screen, if any:
        # one before it was on the clear frame ahead of it.
        last = frozen[-1] if frozen and (not shown or frozen[-1]["t"] > shown[-1]["t"]) else None
        sup = ctx.sup_events(t)
        first = next((e for e in sup if e["kind"] == "first_frame"), None)
        raises = [e for e in sup if e["kind"] == "raise"]
        raised = next((e for e in sup if e["kind"] == "focus" and e.get("app_id") == "couchmix-game"
                       and e.get("ok") and first and e["t"] >= first["t"]), None)
        covered = [e for e in kinds("slow_swap") if not last or e["t"] <= last["t"]]
        front = raised if raises else first
        out = {"launch_to_starting_screen_ms": ms(shown[0]["t"] - t if shown else None),
               "first_frame_to_frozen_ms": ms(last["t"] - first["t"] if last and first else None),
               "first_frame_to_raise_ms": ms(raised["t"] - first["t"] if raised and first else None),
               "raised_via": raises[-1]["via"] if raises else "first_frame",
               "frozen_before_front": bool(last and front and last["t"] <= front["t"]),
               "slow_swaps": len(covered),
               "raise_failed": len([e for e in sup if e["kind"] == "raise_failed"]),
               "fallback_freezes": len(kinds("freeze_without_clear_frame")),
               "hidden_frames": len(kinds("hidden_frame")), "game_active": ctx.active("couchmix-game")}
        ok = (running and last and raised and out["frozen_before_front"]
              and not covered and out["raised_via"] != "timeout" and not out["raise_failed"]
              and not out["fallback_freezes"] and not out["hidden_frames"] and out["game_active"] is not False)
        return out, bool(ok), shown, running, t

    fast, fast_ok, fast_shown, _, _ = run("probe.wasc")
    m = ctx.sup.mark()
    t_quit = time.monotonic()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    path = os.path.join(ctx.args.carts, "zz-slow.wasc")
    with open(path, "wb") as f:
        f.write(slow_cart())
    try:
        slow, slow_ok, slow_shown, running, t = run("zz-slow.wasc", after=t_quit)
        ctx.screenshot("slow-cart-running")
        m = ctx.sup.mark()
        t_home = ctx.press_home()
        paused = ctx.sup.wait_state("paused", m, 3)
        painted = ctx.wait_launcher("painted", t_home, state="paused")
        slow["home_to_menu_painted_ms"] = ms(painted and painted["t"] - t_home)
        m = ctx.sup.mark()
        ctx.sup.call("quit")
        ctx.sup.wait_state("idle", m, 10)
    finally:
        os.remove(path)
    slow["starting_screen_up_s"] = round(running["t_recv"] - slow_shown[0]["t"], 2) if slow_shown and running \
        else None
    ok = (fast_ok and not fast_shown and slow_ok and slow_shown and slow_shown[0]["t"] - t >= 1.0
          and paused and painted)
    return {"passed": bool(ok), "metrics": {"fast": fast, "slow": slow}}


def sc_restart_game(ctx):
    """The supervisor's restart over the paused game, as a tool sends it:
    it quits as Quit does, the same cart starts again with the same
    arguments, and the state never goes idle, so the launcher never shows
    home in between (it shows the starting screen, if anything). The
    launcher's Restart game went with the Home menu in milestone 014; the
    command stays, and so does this check, at the supervisor."""
    ctx.ensure_idle()
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(0.5)
    first = ctx.last_launch()
    m = ctx.sup.mark()
    ctx.press_home()
    if not ctx.sup.wait_state("paused", m, 3):
        return {"passed": False, "error": "never paused"}
    time.sleep(0.3)
    m = ctx.sup.mark()
    t = time.monotonic()
    r = ctx.sup.call("restart")
    term = ctx.sup.wait_terminated(m, 10)
    running = ctx.sup.wait_state("running", m, 20)
    second = ctx.last_launch()
    states = [e["state"] for e in ctx.sup.events[m:] if e.get("event") == "state"]
    shown = [e for e in ctx.launcher_events(t) if e["kind"] == "painted" and e.get("state") == "idle"]
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)

    def argv(launch):
        """The runner's command line, past systemd-run's (its unit name differs)."""
        cmd = launch["cmd"]
        return cmd[cmd.index("--") + 1:] if "--" in cmd else cmd
    same = second["t"] > first["t"] and argv(second) == argv(first)
    ok = (r.get("ok") and term and term.get("reason") == "quit" and term.get("restart") is True
          and running and "idle" not in states and same and not shown)
    return {"passed": bool(ok), "metrics": {
        "restart_to_running_ms": ms(running and running["t_recv"] - t), "states": states,
        "same_launch": same, "library_painted_between": len(shown),
        "launcher_active": ctx.active("couchmix-launcher")}}


def sc_force_quit_paused(ctx):
    """The supervisor's force quit while the game is paused (what Close
    game falls back to when a game won't quit; the Home menu's Force quit
    went with it in milestone 014)."""
    ctx.ensure_idle()
    ctx.launch("probe.wasc")
    time.sleep(0.5)
    m = ctx.sup.mark()
    ctx.press_home()
    ctx.sup.wait_state("paused", m, 3)
    m = ctx.sup.mark()
    t = time.monotonic()
    ctx.sup.call("force_quit")
    term = ctx.sup.wait_terminated(m, 10)
    idle = ctx.sup.wait_state("idle", m, 5)
    ok = term and term.get("reason") == "force_quit" and idle
    return {"passed": bool(ok), "metrics": {"reason": term and term.get("reason"),
                                            "force_quit_ms": ms(idle and idle["t_recv"] - t),
                                            "launcher_active": ctx.active("couchmix-launcher")}}


def sc_hang(ctx):
    """A cart that spins inside wc_render() is detected and killed."""
    ctx.ensure_idle()
    m = ctx.sup.mark()
    r, ev = ctx.launch("hang.wasc")
    if not ev:
        return {"passed": False, "error": f"hang cart did not start: {r}"}
    term = ctx.sup.wait_terminated(m, 30)
    ctx.sup.wait_state("idle", m, 5)
    launch = ctx.last_launch()
    frames = read_frames(launch["frames"])
    kills = [e for e in ctx.sup_events(launch["t"]) if e["kind"] == "kill"]
    shown = ctx.wait_launcher("painted", kills[0]["t"] if kills else 0, timeout=3, state="idle")
    last = frames[-1][1] if frames else None
    # The kill says whose hang it was: this cart spins on the main thread.
    main = ((kills[0].get("threads") or {}).get("main") or {}) if kills else {}
    ok = term and term.get("reason") == "hang" and main.get("state") == "R"
    return {"passed": bool(ok), "metrics": {
        "reason": term and term.get("reason"), "detail": term and term.get("detail"),
        "main_thread": main or None,
        "detect_s": round(kills[0]["t"] - last, 2) if kills and last else None,
        "last_frame_to_library_painted_s": round(shown["t"] - last, 2) if shown and last else None,
        "launcher_active": ctx.active("couchmix-launcher")}}


def sc_crash_repeated(ctx):
    """Three traps in a row block the cart until failures are reset."""
    ctx.ensure_idle()
    ctx.sup.call("reset_failures", cart="crash.wasc")
    reasons = []
    for _ in range(3):
        m = ctx.sup.mark()
        ctx.sup.call("launch", cart="crash.wasc")
        term = ctx.sup.wait_terminated(m, 20)
        reasons.append(term and term.get("reason"))
        ctx.sup.wait_state("idle", m, 5)
    fourth = ctx.sup.call("launch", cart="crash.wasc")
    ctx.sup.call("reset_failures", cart="crash.wasc")
    ok = reasons == ["trap"] * 3 and not fourth.get("ok") and fourth.get("reason") == "repeated_failures"
    return {"passed": ok, "metrics": {"reasons": reasons, "fourth_launch": fourth.get("reason")}}


def kill_supervisor(ctx):
    """SIGKILL the supervisor and connect to the one systemd starts. What
    its writer has queued is on disk first: the failure count goes there a
    moment after each failure, through the same writer as every record.
    The unit's start limit (5 in 60 s, then the reboot unit) is reset
    first, so a check's kills never add up to a reboot."""
    ctx.sup.call("sync", timeout=60)
    subprocess.run(["systemctl", "--user", "reset-failed", "couchmix-supervisor.service"])
    t = time.monotonic()
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", "couchmix-supervisor.service"])
    time.sleep(0.5)
    ctx.sup = Sup(ctx.args.socket, timeout=20)
    ctx.sup.call("status", timeout=30)  # answered after the reap and reconcile
    return time.monotonic() - t


def failures(ctx, cart):
    return (ctx.sup.call("list").get("failures") or {}).get(cart, 0)


def sc_crash_repeated_restart(ctx):
    """crash_repeated with the supervisor killed after each trap: the count
    is on disk (milestone 011), so it's 1, 2, 3 after the restarts and the
    fourth launch is refused. Play anyway's reset outlives a restart too."""
    if not ctx.systemd():
        return {"skipped": "needs the systemd user services"}
    ctx.ensure_idle()
    ctx.sup.call("reset_failures", cart="crash.wasc")
    reasons, counts, back = [], [], []
    for _ in range(3):
        m = ctx.sup.mark()
        ctx.sup.call("launch", cart="crash.wasc")
        term = ctx.sup.wait_terminated(m, 20)
        reasons.append(term and term.get("reason"))
        ctx.sup.wait_state("idle", m, 5)
        back.append(round(kill_supervisor(ctx), 2))
        counts.append(failures(ctx, "crash.wasc"))
    fourth = ctx.sup.call("launch", cart="crash.wasc")
    ctx.sup.call("reset_failures", cart="crash.wasc")
    back.append(round(kill_supervisor(ctx), 2))
    after_reset = failures(ctx, "crash.wasc")
    ok = (reasons == ["trap"] * 3 and counts == [1, 2, 3] and not fourth.get("ok")
          and fourth.get("reason") == "repeated_failures" and after_reset == 0)
    return {"passed": ok, "metrics": {
        "reasons": reasons, "count_after_each_restart": counts, "fourth_launch": fourth.get("reason"),
        "count_after_reset_and_restart": after_reset, "supervisor_back_s": back,
        "launcher_active": ctx.active("couchmix-launcher")}}


def sc_malformed(ctx):
    """A cart that isn't valid wasm is rejected before anything runs."""
    ctx.ensure_idle()
    path = os.path.join(ctx.args.carts, "zz-malformed.wasc")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps({"name": "malformed", "abi": 4}))
        z.writestr("cart.wasm", b"this is not wasm")
    try:
        r = ctx.sup.call("launch", cart="zz-malformed.wasc")
    finally:
        os.remove(path)
    ok = not r.get("ok") and r.get("reason") == "malformed"
    return {"passed": ok, "metrics": {"reason": r.get("reason"), "detail": r.get("detail")}}


def init_cart(name_, init, locals_=b"\x00"):
    """A .wasc written byte by byte (no Zig needed), with init as the body
    of its wc_init: wc_get_info returns a wc_info_t at 1024 (ABI 4, 8x8)
    and wc_render does nothing. The same module as spike/tests'
    test_library_kit.init_cart, which this bench mustn't depend on."""
    def leb(n):
        out = bytearray()
        while True:
            b, n = n & 0x7F, n >> 7
            out.append(b | 0x80 if n else b)
            if not n:
                return bytes(out)

    def vec(items):
        return leb(len(items)) + b"".join(items)

    def sec(sid, payload):
        return bytes([sid]) + leb(len(payload)) + payload

    def name(s):
        return leb(len(s)) + s.encode()

    def body(code, decl=b"\x00"):
        return leb(len(decl) + len(code) + 1) + decl + code + b"\x0b"

    info = b"".join(n.to_bytes(4, "little") for n in (4, 8, 8, 4096) + (0,) * 9)
    module = (b"\0asm\x01\x00\x00\x00"
              + sec(1, vec([b"\x60\x00\x01\x7f", b"\x60\x00\x00"]))
              + sec(3, vec([b"\x00", b"\x01", b"\x01"])) + sec(5, vec([b"\x00\x01"]))
              + sec(7, vec([name("memory") + b"\x02\x00", name("wc_get_info") + b"\x00\x00",
                            name("wc_init") + b"\x00\x01", name("wc_render") + b"\x00\x02"]))
              + sec(10, vec([body(b"\x41\x80\x08"), body(init, locals_), body(b"")]))
              + sec(11, vec([b"\x00\x41\x80\x08\x0b" + leb(len(info)) + info])))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"name": name_, "version": "1.0", "abi": 4}))
        z.writestr("cart.wasm", module)
    return buf.getvalue()


def stall_cart():
    """wc_init spins forever: it loads, but never draws a frame."""
    return init_cart("Stall", b"\x03\x40\x0c\x00\x0b")  # loop, br 0, end


def slow_cart(count=10**9):
    """wc_init counts to count (under 2**31), then the cart runs: a billion
    took 2.2 s in the Docker sim, longer on the Pi."""
    imm, n = bytearray(), count  # count as a signed LEB128
    while True:
        b, n = n & 0x7F, n >> 7
        if n == 0 and not b & 0x40:
            imm.append(b)
            break
        imm.append(b | 0x80)
    # loop: local.get 0, i32.const 1, i32.add, local.tee 0, i32.const count, i32.lt_u, br_if 0
    return init_cart("Slow", b"\x03\x40\x20\x00\x41\x01\x6a\x22\x00\x41" + bytes(imm)
                     + b"\x49\x0d\x00\x0b", locals_=b"\x01\x01\x7f")


def sc_launch_deadline(ctx):
    """A cart stuck in wc_init is killed at the launch deadline, and the
    launcher says it took too long to start (the Qt launcher's toast; the
    stand-in's message line isn't logged)."""
    ctx.ensure_idle()
    starts = [e for e in ctx.sup_events() if e["kind"] == "supervisor_start"]
    deadline = (starts[-1].get("args") or {}).get("launch_deadline", 15.0) if starts else 15.0
    path = os.path.join(ctx.args.carts, "zz-stall.wasc")
    with open(path, "wb") as f:
        f.write(stall_cart())
    try:
        m = ctx.sup.mark()
        r = ctx.sup.call("launch", cart="zz-stall.wasc")
        if not r.get("ok"):
            return {"passed": False, "error": f"stall cart refused: {r}"}
        launch = ctx.last_launch()
        term = ctx.sup.wait_terminated(m, deadline + 10)
        ctx.sup.wait_state("idle", m, 5)
    finally:
        os.remove(path)
        ctx.sup.call("reset_failures", cart="zz-stall.wasc")
    kills = [e for e in ctx.sup_events(launch["t"]) if e["kind"] == "kill"]
    killed_after = kills[0]["t"] - launch["t"] if kills else None
    told = None
    for _ in range(150):
        told = next((e["text"] for e in ctx.launcher_events(launch["t"])
                     if e["kind"] == "toast" and "took too long to start" in e.get("text", "")), None)
        if told:
            break
        time.sleep(0.02)
    # The stand-in says it on its message line, which it doesn't log.
    ok = (term and term.get("reason") == "launch_timeout" and killed_after is not None
          and deadline <= killed_after < deadline + 1 and (told or not ctx.qt_launcher()))
    shown = [e for e in ctx.launcher_events(launch["t"]) if e["kind"] == "launch_shown"]
    return {"passed": bool(ok), "metrics": {
        "reason": term and term.get("reason"), "deadline_s": deadline,
        "killed_after_s": round(killed_after, 2) if killed_after else None,
        "starting_screen_shown": bool(shown),
        "toast": told, "launcher_active": ctx.active("couchmix-launcher")}}


def sc_oom(ctx):
    """memhog grows until the cgroup's MemoryMax kills it; the launcher stays responsive."""
    ctx.ensure_idle()
    m = ctx.sup.mark()
    r, ev = ctx.launch("memhog.wasc")
    if not ev:
        return {"passed": False, "error": f"memhog did not start: {r}"}
    rtts = []
    term = None
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        t = time.monotonic()
        ctx.sup.call("status")
        rtts.append(time.monotonic() - t)
        term = ctx.sup.wait_terminated(m, 0.1)
        if term:
            break
    ctx.sup.wait_state("idle", m, 5)
    log = open(ctx.last_launch()["log"], errors="replace").read()
    peak = [int(x.split()[0]) for x in log.split("memhog: ")[1:] if x.split()[0].isdigit()]
    ok = term and term.get("reason") == "oom"
    return {"passed": bool(ok), "metrics": {"reason": term and term.get("reason"),
                                            "detail": term and term.get("detail"),
                                            "peak_logged_mib": max(peak) if peak else None,
                                            "status_rtt_ms_max": ms(max(rtts) if rtts else None),
                                            "launcher_active": ctx.active("couchmix-launcher")}}


# ─── big asset loads (milestone 019) ──────────────────────────────────────

MiB = 1 << 20
# The big_loads cart's two assets: (name, size, deflated). Stored random
# bytes, as baked art that's compressed already is, and text-like bytes
# that deflate takes to about half. Both are loaded into one buffer.
BIG_ASSETS = (("a256.bin", 256 * MiB, False), ("b600.bin", 600 * MiB, True))
# The load_loop cart's one asset: a small one, loaded over and over.
LOOP_ASSETS = (("s1.bin", 1 * MiB, False),)
# The validator's one-file cap (library/validate.py's CAPS["entry_bytes"],
# 512 MiB since 2026-10-08), which the supervisor's is unless it has
# --max-entry-bytes.
ENTRY_CAP = 512 * MiB


def bigload_main_assets(entry_cap):
    """BIG_ASSETS as the console takes them: its validator refuses a file
    over entry_cap, so the deflated one is as big as that allows (512 MiB
    as shipped), which is still past the heartbeat deadline on the Pi from
    a cold card."""
    if entry_cap >= BIG_ASSETS[1][1]:
        return BIG_ASSETS
    size = min(BIG_ASSETS[1][1], entry_cap)
    return BIG_ASSETS[0], (f"b{size >> 20}.bin", size, True)
BL_INFO, BL_TIME, BL_STEP, BL_NEXT, BL_FLAG, BL_STRS, BL_FB = 0x400, 0x500, 0x600, 0x608, 0x610, 0x800, 0x1000
BL_DEST = 1 * MiB


def bigload_marks(k):
    """The words planted at the start and end of asset k, which the cart
    checks after loading it."""
    head = 0x4C474942 + k  # "BIGL"
    return head, head ^ 0xFFFFFFFF


def bigload_wasm(threaded, start_ms, gap_ms=2000.0, assets=None, loop=False):
    """The big_loads cart's module, ABI 4, 8x8, byte by byte like
    init_cart. assets: BIG_ASSETS unless given. wc_render waits until the
    cart's time_ms reaches start_ms,
    then loads the first asset (a256.bin) and, gap_ms of game time later,
    the second (b600.bin), both into the buffer at BL_DEST, and logs
    "bigload a256 ok" (or BAD) when the size and both planted words are
    right; the same for the second. Game time
    leaves out a long load past its first 250 ms (the runner's clamp), so
    the gap comes after the load. threaded: a WASI-threads cart instead
    (shared memory, imported as the runner's threads need), whose wc_render
    logs "bigload worker start" at start_ms, spawns a thread that makes the
    same two loads, and logs "bigload worker done" once it has, rendering
    all the while. loop: at start_ms wc_render loads the first asset over
    and over and never returns, as a cart stuck in a retry loop would."""
    assets = assets or BIG_ASSETS
    def leb(n):
        out = bytearray()
        while True:
            b, n = n & 0x7F, n >> 7
            out.append(b | 0x80 if n else b)
            if not n:
                return bytes(out)

    def sleb(n):
        out = bytearray()
        while True:
            b, n = n & 0x7F, n >> 7
            if (n == 0 and not b & 0x40) or (n == -1 and b & 0x40):
                out.append(b)
                return bytes(out)
            out.append(b | 0x80)

    def vec(items):
        return leb(len(items)) + b"".join(items)

    def sec(sid, payload):
        return bytes([sid]) + leb(len(payload)) + payload

    def name(s):
        return leb(len(s)) + s.encode()

    def i32(v):
        return b"\x41" + sleb(v - (1 << 32) if v >= 1 << 31 else v)

    def f64(v):
        return b"\x44" + struct.pack("<d", v)

    load32, store32 = b"\x28\x02\x00", b"\x36\x02\x00"
    load64, store64 = b"\x2b\x03\x00", b"\x39\x03\x00"
    eq, and_, if_, else_, end, ret = b"\x46", b"\x71", b"\x04\x40", b"\x05", b"\x0b", b"\x0f"

    strs, data = {}, []

    def s(text):
        if text not in strs:
            b = text.encode()
            at = data[-1][0] + len(data[-1][1]) + 1 if data else BL_STRS
            strs[text] = (at, len(b))
            data.append((at, b))
        return strs[text]

    imports = [name("wasi") + name("thread-spawn") + b"\x00" + leb(4)] if threaded else []
    imports += [name("env") + name("wc_log") + b"\x00" + leb(2),
                name("env") + name("wc_load_asset") + b"\x00" + leb(3)]
    spawn, log_fn, load_fn = 0, len(imports) - 2, len(imports) - 1
    get_info = len(imports)
    region = max(size for _, size, _ in assets)
    pages = (BL_DEST + region) // 65536 + 1

    def call(f):
        return b"\x10" + leb(f)

    def log(text):
        p, n = s(text)
        return i32(p) + i32(n) + call(log_fn)

    def load(k, local):
        nm, size, _ = assets[k]
        head, tail = bigload_marks(k)
        p, n = s(nm)
        label = nm.split(".")[0]
        return (i32(p) + i32(n) + i32(BL_DEST) + i32(region) + call(load_fn) + b"\x21" + leb(local)
                + b"\x20" + leb(local) + i32(size) + eq
                + i32(BL_DEST) + load32 + i32(head) + eq + and_
                + i32(BL_DEST + size - 4) + load32 + i32(tail) + eq + and_
                + if_ + log(f"bigload {label} ok") + else_ + log(f"bigload {label} BAD") + end)

    time_ms = i32(BL_TIME) + load64
    timed = time_ms + i32(BL_NEXT) + load64 + b"\x66" + and_       # && time_ms >= next
    flagged = i32(BL_FLAG) + b"\xfe\x10\x02\x00" + and_               # && the thread's flag

    def step(k, body, cond):
        return i32(BL_STEP) + load32 + i32(k) + eq + cond + if_ + body + ret + end

    def then(k):  # on to step k, gap_ms of game time from now
        return (i32(BL_STEP) + i32(k) + store32
                + i32(BL_NEXT) + time_ms + f64(gap_ms) + b"\xa0" + store64)

    if threaded:
        render = (step(0, log("bigload worker start") + i32(0) + call(spawn) + i32(0) + b"\x48"
                       + if_ + log("bigload worker BAD spawn") + end + then(1), timed)
                  + step(1, log("bigload worker done") + then(2), flagged))
        thread = load(0, 2) + load(1, 2) + i32(BL_FLAG) + i32(1) + b"\xfe\x17\x02\x00"
    elif loop:
        p, n = s(assets[0][0])
        spin = (b"\x03\x40" + i32(p) + i32(n) + i32(BL_DEST) + i32(region) + call(load_fn) + b"\x1a"
                + b"\x0c\x00" + end)  # loop: wc_load_asset, drop, br 0
        render = step(0, log("bigload loop start") + spin, timed)
    else:
        render = step(0, load(0, 0) + then(1), timed) + step(1, load(1, 0) + then(2), timed)
    init = i32(BL_NEXT) + f64(float(start_ms)) + store64

    def body(code, locals_=b"\x00"):
        b = locals_ + code + end
        return leb(len(b)) + b

    funcs = [b"\x00", b"\x01", b"\x01"] + ([b"\x02"] if threaded else [])
    codes = [body(i32(BL_INFO)), body(init), body(render, b"\x01\x01\x7f")]
    exports = [name("wc_get_info") + b"\x00" + leb(get_info), name("wc_init") + b"\x00" + leb(get_info + 1),
               name("wc_render") + b"\x00" + leb(get_info + 2)]
    if threaded:
        imports.append(name("env") + name("memory") + b"\x02\x03" + leb(pages) + leb(pages))
        codes.append(body(thread, b"\x01\x01\x7f"))
        exports.append(name("wasi_thread_start") + b"\x00" + leb(get_info + 3))
        memory = b""
    else:
        memory = sec(5, vec([b"\x01" + leb(pages) + leb(pages)]))
        exports.append(name("memory") + b"\x02\x00")
    info = struct.pack("<18I", 4, 8, 8, BL_FB, 0, 0, 0, 0, 0, 0, BL_TIME, *([0] * 7))
    segs = [(BL_INFO, info)] + data
    types = [b"\x60\x00\x01\x7f", b"\x60\x00\x00", b"\x60\x02\x7f\x7f\x00",
             b"\x60\x04\x7f\x7f\x7f\x7f\x01\x7f", b"\x60\x01\x7f\x01\x7f"]
    return (b"\0asm\x01\x00\x00\x00" + sec(1, vec(types)) + sec(2, vec(imports)) + sec(3, vec(funcs))
            + memory + sec(7, vec(exports)) + sec(10, vec(codes))
            + sec(11, vec([b"\x00" + i32(a) + end + leb(len(d)) + d for a, d in segs])))


def bigload_cart(path, threaded, start_ms, assets=None, loop=False):
    """Writes the big_loads cart to path, a chunk at a time (it's about
    560 MB): manifest.json, cart.wasm (bigload_wasm) and assets (BIG_ASSETS
    unless given), each with its marks planted at its start and end. A zip of its own making,
    under 4 GiB, so no zip64, and deflated at level 1 to be quick on the
    Pi. Returns the seconds it took."""
    t0 = time.monotonic()
    date = (2026 - 1980) << 9 | 10 << 5 | 7
    chunk = 4 * MiB
    r = random.Random(19)
    words = [bytes(r.choice(b"etaoinshrdlucmfwyp") for _ in range(r.randint(2, 9))) for _ in range(4000)]
    text = bytearray()
    while len(text) < chunk:
        text += r.choice(words) + b" "
    text = bytes(text[:chunk])

    assets = assets or BIG_ASSETS

    def pieces(k):
        _, size, deflated = assets[k]
        head, tail = bigload_marks(k)
        for at in range(0, size, chunk):
            b = bytearray(text if deflated else os.urandom(chunk))[:size - at]
            if at == 0:
                b[:4] = struct.pack("<I", head)
            if at + len(b) == size:
                b[-4:] = struct.pack("<I", tail)
            yield bytes(b)

    manifest = json.dumps({"name": "Big Loads" + (" (threads)" if threaded else ""), "version": "1.0",
                           "abi": 4}).encode()
    files = [("manifest.json", False, [manifest]),
             ("cart.wasm", False, [bigload_wasm(threaded, start_ms, assets=assets, loop=loop)])]
    files += [(nm, deflated, pieces(k)) for k, (nm, _, deflated) in enumerate(assets)]
    entries = []
    with open(path, "wb") as f:
        for nm, deflated, chunks in files:
            nb, ofs, method = nm.encode(), f.tell(), 8 if deflated else 0
            f.write(bytes(30 + len(nb)))
            z = zlib.compressobj(1, zlib.DEFLATED, -15) if deflated else None
            crc = csize = usize = 0
            for c in chunks:
                crc, usize = zlib.crc32(c, crc), usize + len(c)
                out = z.compress(c) if z else c
                f.write(out)
                csize += len(out)
            if z:
                out = z.flush()
                f.write(out)
                csize += len(out)
            after = f.tell()
            f.seek(ofs)
            f.write(struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, method, 0, date, crc, csize, usize,
                                len(nb), 0) + nb)
            f.seek(after)
            entries.append((nb, method, crc, csize, usize, ofs))
        cd = f.tell()
        for nb, method, crc, csize, usize, ofs in entries:
            f.write(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, method, 0, date, crc, csize,
                                usize, len(nb), 0, 0, 0, 0, 0, ofs) + nb)
        f.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries), f.tell() - cd, cd, 0))
    return time.monotonic() - t0


def drop_caches():
    """Write back, then drop the page cache, so the next reads come off the
    card as a game's first loads after a boot do. The Pi's console user has
    sudo without a password; the sim's bench is root. False if neither
    works (a container whose /proc/sys is read-only)."""
    cmd = ["sh", "-c", "sync && echo 3 > /proc/sys/vm/drop_caches"]
    if os.geteuid() != 0:
        cmd = ["sudo", "-n"] + cmd
    try:
        return subprocess.run(cmd, capture_output=True, timeout=300).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def vm_hwm(pid):
    """A process's peak resident memory (VmHWM) in bytes, or None. Unlike
    the scope's memory.peak, it leaves out the page cache, which a cold
    load fills as fast as it reads and which the kernel takes back at
    MemoryMax instead of killing anything."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def parse_size(s):
    """systemd's sizes as the supervisor takes them: 1G, 600M, 4096."""
    s = str(s).strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}.get(s[-1:], 1)
    return int(float(s[:-1] if mult > 1 else s) * mult)


def sup_args(ctx):
    """The running supervisor's arguments, from its last start record (in
    file order: timestamps start again at every boot). It may have started
    long before the bench. {} if the log has rotated past it."""
    for path in (ctx.sup_log.path, ctx.sup_log.path + ".1"):
        starts = [e for e in read_jsonl(path) if e.get("kind") == "supervisor_start"]
        if starts:
            return starts[-1].get("args") or {}
    return {}


def read_text(path):
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def bigload_seen(seen, text, keys):
    """When each of keys first showed in a log the bench is polling."""
    for k in keys:
        if k not in seen and k in text:
            seen[k] = time.monotonic()


def big_load_keys(assets):
    return [f"bigload {nm.split('.')[0]} {r}" for nm, _, _ in assets for r in ("ok", "BAD")]


def big_loads_main(ctx, sa, mem_max):
    """big_loads on the main thread, through the supervisor: see
    sc_big_loads."""
    warmup = float(sa.get("warmup", 10.0))
    deadline = float(sa.get("heartbeat_deadline", ctx.args.heartbeat_deadline))
    cart = "zz-bigload.wasc"
    path = os.path.join(ctx.args.carts, cart)
    # The validator's one-file cap, unless the supervisor was started with
    # another.
    cap = parse_size(sa.get("max_entry_bytes")) if sa.get("max_entry_bytes") else ENTRY_CAP
    assets = bigload_main_assets(cap)
    (a_name, a_total, _), (b_name, b_total, _) = assets
    a_label, b_label = a_name.split(".")[0], b_name.split(".")[0]
    ctx.ensure_idle()
    out = {"entry_cap_mib": cap >> 20, "assets_mib": [a_total >> 20, b_total >> 20],
           "cart_build_s": round(bigload_cart(path, False, (warmup + 2) * 1000, assets=assets), 1)}
    # The launcher lists it again, as after a couchmix-dev push: Home then
    # shows its tile first and focused, and A on it resumes.
    ctx.sup.call("carts_changed")
    time.sleep(1.0)
    mode = ctx.sup.call("status").get("pause_mode")
    # Home mid-load is the runner's own suspend: SIGSTOP would stop the
    # load wherever it was.
    ctx.sup.call("set_pause_mode", mode="coop")
    t_home = t_res = susp = launch = resumed = a_num = None
    try:
        out["page_cache_dropped"] = drop_caches()
        r, ev = ctx.launch(cart, timeout=float(sa.get("launch_deadline", 15.0)) + 5)
        if not r.get("ok"):
            return False, {**out, "error": f"refused: {r}"}
        if not ev:
            return False, {**out, "error": "the cart never drew its first frame"}
        launch = ctx.last_launch()
        seen = {}
        stop_by = time.monotonic() + warmup + 120
        while time.monotonic() < stop_by:
            evs = ctx.sup_events(launch["t"])
            if any(e["kind"] == "terminated" for e in evs):
                break
            bigload_seen(seen, read_text(launch["log"]), big_load_keys(assets))
            b_done = any(k.startswith(f"bigload {b_label}") for k in seen)
            if a_num is None and any(k.startswith(f"bigload {a_label}") for k in seen):
                # The first asset is in (its log line comes straight after
                # the load): its load number, or none if it sent no
                # progress. The second's are past it, which tells the two
                # apart when they're the same size.
                a_num = max((e["load"] for e in evs if e["kind"] == "loading" and e["total"] == a_total),
                            default=0)
            if t_home is None:
                if b_done:
                    break  # over before Home could go in: reported below
                if a_num is not None and any(e["kind"] == "loading" and e["total"] == b_total
                                             and e["load"] > a_num and e["done"] < e["total"] for e in evs):
                    t_home = ctx.press_home()
            elif t_res is None:
                susp = next((e for e in evs if e["kind"] == "runner_suspended"
                             and e["runner_us"] / 1e6 >= t_home), None)
                if susp and time.monotonic() - susp["runner_us"] / 1e6 >= 1.0:
                    m = ctx.sup.mark()
                    if ctx.pad:
                        t_res = ctx.pad.tap("a")  # the suspended game's tile
                    else:
                        t_res = time.monotonic()
                        ctx.sup.call("resume", t=t_res)
                    resumed = ctx.sup.wait_state("running", m, 3) is not None
            elif b_done and time.monotonic() - t_res >= 1.5:
                break
            time.sleep(0.05)
        out["vm_hwm_mib"] = (vm_hwm(launch["pid"]) or 0) >> 20
        if ctx.sup.call("status").get("state") in ("running", "paused"):
            ctx.sup.call("quit")
        term = None
        for _ in range(300):
            term = next((e for e in ctx.sup_events(launch["t"]) if e["kind"] == "terminated"), None)
            if term:
                break
            time.sleep(0.05)
    finally:
        if launch and ctx.sup.call("status").get("state") != "idle":
            ctx.ensure_idle()
        if mode:
            ctx.sup.call("set_pause_mode", mode=mode)
        os.remove(path)
        ctx.sup.call("carts_changed")
        ctx.sup.call("reset_failures", cart=cart)
    evs = ctx.sup_events(launch["t"])
    loads = [e for e in evs if e["kind"] == "loading"]
    frames = [f[1] for f in read_frames(launch["frames"])]

    def facts(label, second, total):
        # The second asset's loads are numbered past the first's (a_num).
        ls = [e for e in loads if e["total"] == total
              and (a_num is None or (e["load"] > a_num) == second)]
        mid = [e for e in ls if e["done"] < total]
        end = next((e["runner_us"] / 1e6 for e in ls if e["done"] >= total), None)
        start = [t for t in frames if mid and t < mid[0]["runner_us"] / 1e6]
        after = [t for t in frames if end is not None and t > end]
        return {"loaded": f"bigload {label} ok" in seen,
                "progress_records": len(ls), "seen_mid_load": bool(mid), "seen_at_end": end is not None,
                "load_s": round(end - start[-1], 2) if end and start else None,
                "load_end_to_frame_s": round(after[0] - end, 3) if after else None}, end

    out["a_stored"], _ = facts(a_label, False, a_total)
    out["b_deflated"], b_end = facts(b_label, True, b_total)
    s_at = susp and susp["runner_us"] / 1e6
    home = {"pressed_mid_load": bool(t_home and b_end and t_home < b_end),
            "home_to_load_end_s": round(b_end - t_home, 2) if t_home and b_end else None,
            # The runner's bound: the suspend comes when the frame the load
            # is in ends (wasmcart-native src/main.c).
            "load_end_to_suspended_s": round(s_at - b_end, 3) if s_at and b_end else None,
            "resumed": resumed,
            "frames_while_paused": len([t for t in frames if s_at and t_res and s_at + 0.005 < t < t_res]),
            "resume_to_frame_s": next((round(t - t_res, 3) for t in frames if t_res and t > t_res), None)}
    out["home_mid_load"] = home
    out["reason"] = term and term.get("reason")
    out["detail"] = term and term.get("detail")
    out["scope_memory_peak_mib"] = term and term.get("memory_peak") and term["memory_peak"] >> 20
    a, b = out["a_stored"], out["b_deflated"]
    ok = (out["reason"] == "quit" and a["loaded"] and b["loaded"]
          and all(x["seen_mid_load"] and x["seen_at_end"] for x in (a, b))
          and a["load_end_to_frame_s"] is not None and a["load_end_to_frame_s"] < 0.5
          and home["pressed_mid_load"] and home["load_end_to_suspended_s"] is not None
          and 0 <= home["load_end_to_suspended_s"] < 0.5 and home["frames_while_paused"] == 0
          and home["resume_to_frame_s"] is not None and home["resume_to_frame_s"] < 1.0
          and 0 < out["vm_hwm_mib"] << 20 < mem_max)
    if not home["pressed_mid_load"] and b["loaded"]:
        out["error"] = f"the {b_total >> 20} MiB load was over before Home went in"
    out["heartbeat_deadline_s"] = deadline
    return ok, out


def big_loads_worker(ctx, sa, mem_max):
    """big_loads from a WASI thread: see sc_big_loads. The runner directly,
    offscreen, in a scope with the game's MemoryMax where there are user
    scopes, with its heartbeat fd read here."""
    deadline = float(sa.get("heartbeat_deadline", ctx.args.heartbeat_deadline))
    runner = sa.get("runner") or "wasmcart-run"
    path = os.path.join(ctx.out_dir, "zz-bigload-threads.wasc")
    out = {"cart_build_s": round(bigload_cart(path, True, 1000), 1)}
    keys = ["bigload worker start", "bigload worker done", "bigload worker BAD"] + big_load_keys(BIG_ASSETS)
    frames, seen, hwm = [], {}, 0
    proc = None
    try:
        out["page_cache_dropped"] = drop_caches()
        r, w = os.pipe()
        env = {**os.environ, "COUCHMIX_HEARTBEAT_FD": str(w), "SDL_VIDEODRIVER": "offscreen",
               "SDL_RENDER_DRIVER": "software", "SDL_AUDIODRIVER": "dummy"}
        cmd = [runner, path]
        out["scope"] = bool(shutil.which("systemd-run") and ctx.systemd())
        if out["scope"]:
            cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit=couchmix-bench-bigload-{os.getpid()}",
                   "-p", f"MemoryMax={mem_max}", "-p", "MemorySwapMax=0", "--"] + cmd
        log_path = os.path.join(ctx.out_dir, "bigload-threads.log")
        with open(log_path, "wb") as lf:
            proc = subprocess.Popen(cmd, env=env, pass_fds=(w,), stdout=lf, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        os.close(w)

        def beats():
            with os.fdopen(r, "r") as f:
                for line in f:
                    p = line.split()
                    if len(p) == 3 and p[0] == "F":
                        frames.append(int(p[2]) / 1e6)
        threading.Thread(target=beats, daemon=True).start()
        stop_by = time.monotonic() + 180
        while time.monotonic() < stop_by and proc.poll() is None:
            bigload_seen(seen, read_text(log_path), keys)
            hwm = max(hwm, vm_hwm(proc.pid) or 0)
            if "bigload worker done" in seen or "bigload worker BAD" in seen:
                time.sleep(1.0)  # frames after
                break
            time.sleep(0.05)
        hwm = max(hwm, vm_hwm(proc.pid) or 0)
        out["exited_early"] = proc.poll()
        if proc.poll() is None:
            proc.terminate()
        try:
            out["rc"] = proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out["rc"] = proc.wait()
    finally:
        if proc and proc.poll() is None:
            proc.kill()
        os.remove(path)
    t0, t1 = seen.get("bigload worker start"), seen.get("bigload worker done")
    span = [t for t in frames if t0 and t1 and t0 - 0.2 <= t <= t1 + 0.2]
    gaps = [b - a for a, b in zip(span, span[1:])]
    out.update({"a256_stored_loaded": "bigload a256 ok" in seen, "b600_deflated_loaded": "bigload b600 ok" in seen,
                "loads_s": round(t1 - t0, 2) if t0 and t1 else None,
                "frames_during_loads": len(span),
                "max_frame_gap_s": round(max(gaps), 3) if gaps else None,
                "vm_hwm_mib": hwm >> 20})
    ok = (out["a256_stored_loaded"] and out["b600_deflated_loaded"] and out["exited_early"] is None
          and out["max_frame_gap_s"] is not None and out["max_frame_gap_s"] < deadline
          and 0 < hwm < mem_max)
    return ok, out


def big_loads_loop(ctx, sa):
    """A cart stuck in a loop around wc_load_asset inside one frame (a
    retry of a load that keeps failing, say): the runner's progress lines
    keep it alive, but only up to the supervisor's --load-deadline from its
    last frame; then it's a hang."""
    load_deadline = float(sa.get("load_deadline") or 30.0)
    cart = "zz-loadloop.wasc"
    path = os.path.join(ctx.args.carts, cart)
    ctx.ensure_idle()
    bigload_cart(path, False, 1000, assets=LOOP_ASSETS, loop=True)
    ctx.sup.call("carts_changed")
    launch = term = None
    try:
        m = ctx.sup.mark()
        r, ev = ctx.launch(cart)
        if not ev:
            return False, {"error": f"the loop cart never drew its first frame: {r}"}
        launch = ctx.last_launch()
        term = ctx.sup.wait_terminated(m, load_deadline + 30)
        ctx.sup.wait_state("idle", m, 5)
    finally:
        if launch and ctx.sup.call("status").get("state") != "idle":
            ctx.ensure_idle()
        os.remove(path)
        ctx.sup.call("carts_changed")
        ctx.sup.call("reset_failures", cart=cart)
    evs = ctx.sup_events(launch["t"])
    kills = [e for e in evs if e["kind"] == "kill"]
    loads = [e for e in evs if e["kind"] == "loading"]
    frames = read_frames(launch["frames"])
    last = frames[-1][1] if frames else None
    out = {"load_deadline_s": load_deadline, "reason": term and term.get("reason"),
           "detail": term and term.get("detail"), "loading_records": len(loads),
           "last_load_number": max((e["load"] for e in loads), default=None),
           "kill_after_last_frame_s": round(kills[0]["t"] - last, 2) if kills and last else None}
    after = out["kill_after_last_frame_s"]
    ok = (out["reason"] == "hang" and (out["detail"] or "").startswith("loading for ")
          and after is not None and load_deadline <= after < load_deadline + 1.0)
    return ok, out


def sc_big_loads(ctx):
    """Milestone 019: a game that loads a big asset mid-game, from a cold
    page cache, isn't ended. Each part's page cache is dropped first, as
    after a boot: a stored 256 MiB asset, then a deflated 600 MiB one.

    Main thread, through the supervisor: zz-bigload.wasc loads both once
    the warm-up is over (the launch deadline would cover them before), in
    coop pause mode. Home goes in during the 600 MiB load. Passes if the
    game ends only at the bench's Quit; each load reports progress (the
    supervisor's "loading" records, from the runner's A lines) mid-load and
    at its end; frames come back within 0.5 s of the 256 MiB load's end;
    the suspend comes within 0.5 s of the 600 MiB load's end (the runner
    finishes a load before it suspends), with no frames until Resume and a
    frame within 1 s of it; and the runner's peak RSS stays under the
    game's MemoryMax. The 600 MiB asset is over the validator's one-file
    cap (512 MiB), so on a supervisor without --max-entry-bytes 600M (or
    more) the second asset is a deflated 512 MiB one instead.

    From a WASI thread: the runner runs zz-bigload-threads.wasc itself
    (the console has taken threaded carts since 2026-10-08, but not its
    600 MiB asset), offscreen, in a scope with MemoryMax where there are
    user scopes. Its thread makes the same two
    loads while wc_render goes on. Passes if both load, frames keep coming within the
    heartbeat deadline, and the peak RSS stays under MemoryMax.

    Then the hang check: a cart spinning in wc_render is still ended at
    the deadline (detected within half a second past it). And a cart stuck
    in a loop of 1 MiB loads inside one frame, sending progress for ever,
    is ended as a hang at the supervisor's --load-deadline after its last
    frame (within a second past it)."""
    sa = sup_args(ctx)
    mem_max = parse_size(sa.get("memory_max", "1G"))
    deadline = float(sa.get("heartbeat_deadline", ctx.args.heartbeat_deadline))
    main_ok, main = big_loads_main(ctx, sa, mem_max)
    worker_ok, worker = big_loads_worker(ctx, sa, mem_max)
    hang = sc_hang(ctx)
    detect = (hang.get("metrics") or {}).get("detect_s")
    hang_ok = bool(hang.get("passed")) and detect is not None and detect < deadline + 0.5
    loop_ok, loop = big_loads_loop(ctx, sa)
    return {"passed": main_ok and worker_ok and hang_ok and loop_ok, "metrics": {
        "memory_max_mib": mem_max >> 20, "main_thread": main, "worker_thread": worker,
        "hang": hang.get("metrics") or hang, "load_loop": loop}}


def sc_gl(ctx):
    """A GL cart launches (through Xwayland) and survives Home and Resume."""
    ctx.ensure_idle()
    r, ev = ctx.launch("hello_gl.wasc")
    if not ev:
        return {"passed": False, "error": f"GL cart did not start: {r}"}
    launch = ctx.last_launch()
    time.sleep(1)
    m = ctx.sup.mark()
    ctx.press_home()
    paused = ctx.sup.wait_state("paused", m, 3)
    time.sleep(0.3)
    m = ctx.sup.mark()
    ctx.sup.call("resume")
    running = ctx.sup.wait_state("running", m, 3)
    time.sleep(1)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    term = ctx.sup.wait_terminated(m, 10)
    ok = paused and running and term and term.get("reason") == "quit"
    return {"passed": bool(ok), "metrics": {"video_driver": launch.get("video_driver"),
                                            "frames": len(read_frames(launch["frames"]))}}


def sc_restart_launcher(ctx):
    if not ctx.systemd():
        return {"skipped": "needs the systemd user services"}
    t = time.monotonic()
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", "couchmix-launcher.service"])
    back = ctx.wait_launcher("launcher_start", t, timeout=15)
    return {"passed": back is not None,
            "metrics": {"launcher_back_s": round(back["t"] - t, 2) if back else None}}


def sc_restart_supervisor(ctx):
    if not ctx.systemd():
        return {"skipped": "needs the systemd user services"}
    ctx.ensure_idle()
    ctx.launch("probe.wasc")
    time.sleep(0.5)
    game = ctx.last_launch()
    ctx.sup.call("sync", timeout=60)  # the launch, pending, is on disk
    t = time.monotonic()
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", "couchmix-supervisor.service"])
    time.sleep(0.5)
    ctx.sup = Sup(ctx.args.socket, timeout=20)
    back = time.monotonic()
    st = ctx.sup.call("status")
    time.sleep(1.5)
    r = subprocess.run(["systemctl", "--user", "is-active", (game.get("unit") or "x") + ".scope"],
                       capture_output=True, text=True)
    reaped = [e for e in ctx.sup_events(t) if e["kind"] == "reap_stale"]
    # Killed inside its first --launched-after (10 s): a launch the
    # supervisor didn't see the end of, which the next one counts.
    launched = any(e["kind"] == "launched" and e.get("cart") == "probe.wasc" for e in ctx.sup_events(game["t"]))
    counted = failures(ctx, "probe.wasc")
    ctx.sup.call("reset_failures", cart="probe.wasc")
    ok = st.get("state") == "idle" and r.stdout.strip() != "active" and reaped and counted == (0 if launched else 1)
    return {"passed": bool(ok), "metrics": {"supervisor_back_s": round(back - t, 2),
                                            "state": st.get("state"), "stale_game_reaped": bool(reaped),
                                            "unfinished_launch_counted": counted,
                                            "launcher_active": ctx.active("couchmix-launcher")}}


def reboot_fallback(ctx, unit):
    """Kill unit six times, 1.5 s apart: its five-in-a-minute start limit
    triggers the reboot unit (dry run) exactly once, naming the unit. Then
    the unit is started again."""
    if not ctx.systemd():
        return {"skipped": "needs the systemd user services"}
    dry = os.path.expanduser("~/.config/couchmix/reboot-dry-run")
    if not os.path.exists(dry):
        return {"skipped": f"refusing to really reboot; create {dry}"}
    ctx.ensure_idle()
    # Starts from earlier checks (restart_launcher) count toward the limit.
    subprocess.run(["systemctl", "--user", "reset-failed", unit])
    log = os.path.join(ctx.res, "reboot.log")
    before = open(log).read() if os.path.exists(log) else ""
    for _ in range(6):
        subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", unit])
        time.sleep(1.5)
    time.sleep(2)
    after = open(log).read() if os.path.exists(log) else ""
    fired = after[len(before):].strip()
    state = subprocess.run(["systemctl", "--user", "is-active", unit], capture_output=True,
                           text=True).stdout.strip()
    subprocess.run(["systemctl", "--user", "reset-failed", unit])
    subprocess.run(["systemctl", "--user", "start", unit])
    # Exactly one reboot, for the start limit; none for the single crashes.
    would = fired.count("would reboot")
    return {"passed": would == 1 and unit in fired,
            "metrics": {"reboots": would, "names_the_unit": unit in fired, "state_after": state,
                        "reboot_log": fired}}


def sc_reboot_fallback(ctx):
    """Five supervisor failures in a minute trigger the reboot unit (dry run)."""
    r = reboot_fallback(ctx, "couchmix-supervisor.service")
    if "skipped" not in r:
        ctx.sup = Sup(ctx.args.socket, timeout=20)
    return r


def sc_reboot_fallback_launcher(ctx):
    """The same for the launcher, then it comes back."""
    t = time.monotonic()
    r = reboot_fallback(ctx, "couchmix-launcher.service")
    if "skipped" not in r:
        started = time.monotonic()
        back = ctx.wait_launcher("launcher_start", started, timeout=15)
        r["metrics"]["launcher_back"] = back is not None
        r["metrics"]["took_s"] = round(time.monotonic() - t, 1)
        r["passed"] = r["passed"] and back is not None
    return r


def sc_pad_slots(ctx):
    """Player slots through launcher, supervisor and runner (milestone 002).

    The launcher numbers pads in connection order and hands the table over at
    launch; the runner keeps a pad's slot across a disconnect; a new pad skips
    the held slot; back in the library the numbering carries on.
    """
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    ctx.ensure_idle()
    a = ctx.pad
    b = Pad("couchmix-bench/pad1")
    out = {}
    c = None
    try:
        st = ctx.sup.call("status")
        lib = {v["key"]: int(k) for k, v in (st.get("slots") or {}).items()}
        out["library"] = lib
        if lib.get(a.key) is None or lib.get(b.key) is None:
            return {"passed": False, "error": "launcher did not number both pads", **out}

        t_launch = time.monotonic()
        r, ev = ctx.launch("probe4.wasc")
        if not ev:
            return {"passed": False, "error": f"probe4 did not start: {r}", **out}
        time.sleep(1.0)

        def slot_events(since):
            return [(e["slot"], e["connected"], e["key"]) for e in ctx.sup_events(since)
                    if e["kind"] == "slot"]

        game = {k: s for s, conn, k in slot_events(t_launch) if conn}
        out["game"] = game
        same = game.get(a.key) == lib[a.key] and game.get(b.key) == lib[b.key]

        log_path = ctx.last_launch()["log"]
        before = len(open(log_path, errors="replace").read())
        b.tap("a")
        a.tap("a")
        time.sleep(0.5)
        edges = [int(x) for x in re.findall(r"probe: edge pad=(\d+) .*buttons=0x0*[1-9a-f]",
                                           open(log_path, errors="replace").read()[before:])]
        out["press_slots"] = edges
        pressed_ok = edges == [lib[b.key], lib[a.key]]

        t_move = time.monotonic()
        b.close()
        time.sleep(1.5)
        c = Pad("couchmix-bench/pad2")
        b = Pad("couchmix-bench/pad1")
        time.sleep(0.5)
        moves = slot_events(t_move)
        out["moves"] = moves
        held = (lib[b.key], False, b.key) in moves
        c_slot = next((s for s, conn, k in moves if k == c.key and conn), None)
        b_back = (lib[b.key], True, b.key) in moves
        skipped = c_slot is not None and c_slot not in (lib[a.key], lib[b.key])

        m = ctx.sup.mark()
        ctx.sup.call("quit")
        ctx.sup.wait_state("idle", m, 10)
        time.sleep(1.0)
        after = {v["key"]: int(k) for k, v in (ctx.sup.call("status").get("slots") or {}).items()}
        out["library_after"] = after
        carried = after.get(a.key) == lib[a.key] and after.get(b.key) == lib[b.key] \
            and after.get(c.key) == c_slot
        out.update(same_in_game=same, presses_in_own_slot=pressed_ok, slot_held=held,
                   new_pad_skips_held=skipped, came_back=b_back, carried_to_library=carried)
        out["passed"] = all([same, pressed_ok, held, skipped, b_back, carried])
        return out
    finally:
        b.close()
        if c:
            c.close()


def bt_client(ctx, fake=True):
    """couchmix-bt's socket: (client, None), or (None, why the check skips)."""
    path = os.path.join(os.path.dirname(ctx.args.socket), "couchmix-bt.sock")
    if not os.path.exists(path):
        return None, "no couchmix-bt"
    bt = Sup(path, timeout=5)
    if fake and bt.call("status").get("backend") != "fake":
        return None, "needs couchmix-bt --backend fake"
    return bt, None


def bt_event(bt, kind, since, timeout=8.0, **match):
    return bt.wait(lambda m: m.get("event") == kind and all(m.get(k) == v for k, v in match.items()),
                   since, timeout)


def bt_events(bt, since):
    with bt.cv:
        return list(bt.events[since:])


def pairing_session(bt):
    """The pairing screen's session in couchmix-bt, while it's open."""
    s = bt.call("status").get("session")
    return s if s and s.get("multi") else None


def open_pairing_by_itself(ctx, bt):
    """The launcher opens its pairing screen by itself once no controller is
    connected (milestone 012). Take the bench's pad away and wait for the
    session the screen starts, then plug the pad back in, to close the
    screen with: it stays until closed. Returns the session, or None."""
    session = pairing_session(bt)
    if session:
        return session  # open already
    ctx.pad.close()
    try:
        deadline = time.monotonic() + 15  # the launcher waits ~3 s for a pad to come back
        while not session and time.monotonic() < deadline:
            time.sleep(0.2)
            session = pairing_session(bt)
    finally:
        ctx.pad = Pad()
    return session


def close_pairing(ctx, bt, session):
    """B on the pad closes the pairing screen, which ends its session.
    Returns session_done, or None."""
    m = bt.mark()
    ctx.pad.tap("b")
    done = bt_event(bt, "session_done", m, timeout=5.0, session=session["id"])
    time.sleep(0.3)
    ctx.pad.tap("b")  # out of Settings' Controllers, if it went back there; nothing on home
    time.sleep(0.3)
    return done


def nothing_scans(bt, seconds):
    """No session and the adapter not discovering, every half second for
    this long."""
    end = time.monotonic() + seconds
    while True:
        st = bt.call("status")
        if st.get("session") or (st.get("adapter") or {}).get("discovering"):
            return False
        if time.monotonic() >= end:
            return True
        time.sleep(0.5)


def sc_pairing(ctx):
    """The pairing screen (milestone 012), with the Bluetooth manager's fake
    backend, as a player gets to it.

    A (uinput) power button opens the power menu and never pairs. With the
    bench's pad gone, the launcher opens its pairing screen by itself after
    its grace, and couchmix-bt runs one multi session for it: the fake's own
    pad and two more put in pairing mode all pair in it. With the pad back
    the screen stays; a DualShock 4 on a cable asks to pair and A on the pad
    answers. B closes the screen, which ends the session with one
    session_done, and nothing scans after.
    """
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    bt, why = bt_client(ctx)
    if why:
        return {"skipped": why}
    from evdev import UInput, ecodes as e
    ctx.ensure_idle()
    session = pairing_session(bt)
    if session:  # open since before the bench's pad came: close it
        close_pairing(ctx, bt, session)
    bt.call("fake", op="unadvertise")  # so the fake offers its own pad when the screen opens
    out, forget = {}, []
    mine = ("E4:17:D8:00:02:AA", "E4:17:D8:00:02:AB")
    power = UInput({e.EV_KEY: [e.KEY_POWER]}, name="Couchmix Test Power Button")
    try:
        time.sleep(4.0)  # the launcher rescans for power buttons every few seconds
        m, t0 = bt.mark(), time.monotonic()
        power.write(e.EV_KEY, e.KEY_POWER, 1); power.syn()
        power.write(e.EV_KEY, e.KEY_POWER, 0); power.syn()
        out["power_opens_the_power_menu"] = bool(ctx.wait_launcher("power_menu", t0, timeout=3.0,
                                                                   why="power_button"))
        time.sleep(0.3)
        ctx.pad.tap("b")  # Cancel
        time.sleep(1.5)
        out["power_never_pairs"] = not bt_event(bt, "discovering", m, timeout=0, on=True) \
            and pairing_session(bt) is None
    finally:
        power.close()

    # The last pad goes: the pairing screen by itself, after its grace.
    m, t1 = bt.mark(), time.monotonic()
    ctx.pad.close()
    pad_gone = True
    try:
        opened = ctx.wait_launcher("pair_open", t1, timeout=15, why="no_controller")
        out["no_pad_opens_pairing"] = bool(opened)
        out["opened_after_s"] = round(opened["t"] - t1, 1) if opened else None
        session = None
        deadline = time.monotonic() + 5
        while not session and time.monotonic() < deadline:
            time.sleep(0.2)
            session = pairing_session(bt)
        out["multi_session"] = bool(session)
        if not session:
            out["passed"] = False
            out["error"] = "no pairing session with no controller connected (is another one connected?)"
            return out
        sid = session["id"]
        # The fake puts a pad of its own in pairing mode as the session
        # starts; two more follow it.
        own = bt_event(bt, "paired", m, timeout=10.0, session=sid)
        if own:
            forget.append(own["address"])
        out["fake_pad_paired"] = bool(own and bt_event(bt, "connected", m, timeout=5.0,
                                                       address=own["address"]))
        for i, address in enumerate(mine):
            forget.append(address)
            bt.call("fake", op="advertise", address=address, name="Pro Controller", after=0.5)
            out[f"pad_{i + 1}_paired"] = bool(bt_event(bt, "paired", m, timeout=15, session=sid,
                                                       address=address)
                                              and bt_event(bt, "connected", m, timeout=5.0,
                                                           address=address))
        out["one_session"] = len([x for x in ctx.launcher_events(t1)
                                  if x["kind"] == "pair_start_sent"]) == 1 \
            and (pairing_session(bt) or {}).get("id") == sid
        listed = [p["address"] for p in bt.call("list").get("pads", [])]
        out["listed"] = all(a in listed for a in mine)

        # The pad's back; the screen stays until it's closed.
        ctx.pad = Pad()
        pad_gone = False
        m, t2 = bt.mark(), time.monotonic()
        cable = "1C:A0:B8:00:00:01"
        forget.append(cable)
        bt.call("fake", op="authorize", address=cable)
        asked = ctx.wait_launcher("prompt", t2, timeout=5.0)
        time.sleep(0.3)
        ctx.pad.tap("a")
        closed = bt_event(bt, "prompt_closed", m, timeout=5.0)
        trusted = [p for p in bt.call("list").get("pads", []) if p["address"] == cable]
        out["cable_prompt_answered"] = bool(asked and closed and closed.get("result") == "accepted"
                                            and trusted and trusted[0].get("trusted"))
        out["still_open"] = not ctx.wait_launcher("pair_close", t1, timeout=0.3) \
            and (pairing_session(bt) or {}).get("id") == sid
        ctx.screenshot("pairing_screen")

        m, t3 = bt.mark(), time.monotonic()
        done = close_pairing(ctx, bt, session)
        out["b_closes_it"] = bool(ctx.wait_launcher("pair_close", t3, timeout=3.0, why="back"))
        out["one_session_done"] = bool(done and done.get("result") == "canceled") \
            and len([x for x in bt_events(bt, m) if x.get("event") == "session_done"]) == 1
        out["nothing_scans_after"] = nothing_scans(bt, 2.0)
    finally:
        if pad_gone:
            ctx.pad = Pad()
        bt.call("fake", op="unadvertise")
        if pairing_session(bt):
            bt.call("pair_cancel")
        for address in forget:
            bt.call("forget", address=address)
    out["passed"] = all(v for k, v in out.items() if k not in ("passed", "opened_after_s"))
    return out


def sc_multi_pair(ctx):
    """Two pads put in pairing mode on the pairing screen both pair, one
    after the other, without leaving it (milestone 012), with the Bluetooth
    manager's fake backend. One between them that fails to pair doesn't end
    the session; B on the screen does, with one session_done."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    bt, why = bt_client(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    bt.call("fake", op="unadvertise")
    out, done = {}, None
    pads = ["E4:17:D8:00:03:01", "E4:17:D8:00:03:02"]
    bad = "E4:17:D8:00:03:03"
    m = bt.mark()
    session = open_pairing_by_itself(ctx, bt)
    if not session:
        return {"passed": False, "error": "no pairing session with no controller connected "
                                          "(is another one connected?)"}
    sid = session["id"]
    try:
        bt.call("fake", op="advertise", address=pads[0], name="Pro Controller", after=0.3)
        bt.call("fake", op="advertise", address=bad, name="Neighbour's pad", after=0.5,
                pair_error="org.bluez.Error.AuthenticationFailed")
        bt.call("fake", op="advertise", address=pads[1], name="Pro Controller", after=0.7)
        t0 = time.monotonic()
        connected = [bt_event(bt, "connected", m, timeout=20.0, address=a) for a in pads]
        out["took_s"] = round(time.monotonic() - t0, 1)
        out["both_paired"] = all(connected) and all(
            bt_event(bt, "paired", m, timeout=0, session=sid, address=a) for a in pads)
        out["failure_reported"] = bool(bt_event(bt, "failed", m, timeout=5.0, session=sid, address=bad))
        # Each pad's pairing starts once the one before it is done with.
        current, overlap = None, False
        for ev in bt_events(bt, m):
            kind = ev.get("event")
            if kind == "pairing" and ev.get("session") == sid:
                overlap = overlap or current is not None
                current = ev.get("address")
            elif kind in ("connected", "failed") and ev.get("address") == current:
                current = None
        out["one_at_a_time"] = not overlap
        time.sleep(1.0)
        st = pairing_session(bt)
        out["still_open"] = bool(st and st["id"] == sid and set(pads) <= set(st.get("paired", [])))
        out["no_session_done_yet"] = not bt_event(bt, "session_done", m, timeout=0)
        ctx.screenshot("pairing_screen_two_pads")

        done = close_pairing(ctx, bt, session)
        out["b_ends_it_once"] = bool(done and set(pads) <= set(done.get("paired", []))) \
            and len([e for e in bt_events(bt, m) if e.get("event") == "session_done"]) == 1
        out["nothing_scans_after"] = nothing_scans(bt, 2.0)
    finally:
        bt.call("fake", op="unadvertise")
        left = pairing_session(bt)
        if left:
            bt.call("pair_cancel")
        # Leave the fake as it was: forget every pad this session paired,
        # the fake's own one included.
        for address in set((done or left or {}).get("paired") or []) | set(pads):
            bt.call("forget", address=address)
    out["passed"] = all(v for k, v in out.items() if k not in ("passed", "took_s"))
    return out


def sc_no_discovery(ctx):
    """Nothing scans while the pairing screen is closed (milestone 012):
    couchmix-bt has no session and the adapter isn't discovering, with the
    library up and with a game running. Any backend, the Pi's too."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput: with no controller the pairing screen opens by itself"}
    bt, why = bt_client(ctx, fake=False)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    out = {}
    session = pairing_session(bt)
    if session:  # open since before the bench's pad came: close it
        out["closed_first"] = bool(close_pairing(ctx, bt, session))
    out["library"] = nothing_scans(bt, 5.0)
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}", **out}
    out["game"] = nothing_scans(bt, 5.0)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    out["passed"] = all(out.values())
    return out


# ─── the library, through the launcher (milestone 014) ───────────────────


class CartHost:
    """A bench cart served on 127.0.0.1, to add to the library by URL: a
    dev cart from --carts with its manifest rewritten (a name of the
    bench's, and whatever else the check needs). The library takes plain
    http from the loopback, as the soak's server does."""

    def __init__(self, ctx, name, cart, **manifest):
        # A dev cart's name, or a path (the spike's fixtures).
        with zipfile.ZipFile(cart if os.sep in cart else os.path.join(ctx.args.carts, cart)) as z:
            files = {i.filename: z.read(i) for i in z.infolist()}
        m = json.loads(files.get("manifest.json") or b"{}")
        m.update(name=name, version=f"bench-{int(time.time())}", **manifest)
        files["manifest.json"] = json.dumps(m).encode()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for fn, data in files.items():
                z.writestr(fn, data)
        body = buf.getvalue()
        path = "/" + re.sub(r"[^a-z0-9]+", "-", name.lower()) + f"-{int(time.time() * 1000)}.wasc"

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 -- the stdlib's name
                if self.path != path:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}{path}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def add_game(ctx, host, timeout=60):
    """host's cart added and installed: (its id, None), or (None, why not)."""
    r = ctx.sup.call("add", url=host.url, timeout=10)
    if not r.get("ok"):
        return None, f"add refused: {r}"
    gid = r["id"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rec = ctx.sup.call("game", id=gid).get("game") or {}
        if rec.get("state") in ("not_installed", "failed") and not rec.get("download"):
            ctx.sup.call("download", id=gid)
        elif rec.get("state") == "installed" and not rec.get("download"):
            return gid, None
        elif rec.get("state") == "unplayable":
            return gid, f"unplayable: {rec.get('unplayable')}"
        time.sleep(0.25)
    return gid, "not installed in time"


def all_games_order(ctx):
    """The library's games as the launcher lays them out (library_ui's
    sort_games): recently played first, then the most recently added."""
    games = ctx.sup.call("library").get("games") or []
    return [g["id"] for g in sorted(games, key=lambda g: (-(g.get("last_played") or 0), -(g.get("added") or 0),
                                                          str(g.get("name") or "").lower()))]


def to_tile(ctx, gid):
    """On the pad, from home: right to the row's end (it doesn't wrap),
    All games, A, then over and down to gid's tile (six across). The
    launcher's focus record, or None."""
    for _ in range(14):  # home's twelve games and All games, and one more
        ctx.pad.tap("right")
        time.sleep(0.06)
    time.sleep(0.3)
    t = ctx.pad.tap("a")
    if not ctx.wait_launcher("screen", t, timeout=3, screen="all"):
        return None
    i = all_games_order(ctx).index(gid)
    for b in ["down"] * (i // 6) + ["right"] * (i % 6):
        ctx.pad.tap(b)
        time.sleep(0.12)
    time.sleep(0.3)
    moved = [e for e in ctx.launcher_events(t) if e["kind"] == "focus_moved" and e.get("screen") == "all"]
    return {"index": i, "at": moved[-1]["to"] if moved else 0}


def close_from_home(ctx):
    """Home over the game, Options, Close game: the terminated record."""
    m = ctx.sup.mark()
    t = ctx.pad.tap("home")
    if not ctx.sup.wait_state("paused", m, 3):
        return None
    ctx.wait_launcher("painted", t, state="paused")
    time.sleep(0.3)
    ctx.pad.tap("start")
    time.sleep(0.4)
    m = ctx.sup.mark()
    ctx.pad.tap("a")  # Close game
    term = ctx.sup.wait_terminated(m, 15)
    ctx.sup.wait_state("idle", m, 5)
    time.sleep(0.5)
    return term


def library_check(ctx):
    """Why a check of the launcher's library flows can't run, or None."""
    if not ctx.pad:
        return "needs --pad uinput"
    if not ctx.qt_launcher():
        return "needs the Qt launcher (milestone 014's model; the stand-in keeps the old one)"
    if not ctx.sup.call("library").get("ok"):
        return "needs a supervisor with a library"
    return None


def sc_network_question(ctx):
    """The network question, end to end (milestone 007, through milestone
    014's screens): a game whose manifest asks for the network, added by
    URL. A on its tile asks first; Not now (B) starts it with the runner's
    networking off (--no-net) and keeps that answer; the next A asks
    nothing. Allow network in its Game info (Options, Game info) starts the
    one after with it on. The game is removed after."""
    why = library_check(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    host = CartHost(ctx, "Bench Network", "probe.wasc", net={"domains": ["peer.test"]})
    gid, out = None, {}
    try:
        gid, err = add_game(ctx, host)
        if err:
            return {"passed": False, "error": err}

        def run(answer):
            """A on the tile (and answer the question, if one's asked):
            whether it asked, and the launch's runner command line."""
            at = to_tile(ctx, gid)
            if not at or at["at"] != at["index"]:
                return None, None
            m = ctx.sup.mark()
            t = ctx.pad.tap("a")
            asked = ctx.wait_launcher("confirm_open", t, timeout=1.5, cmd="network")
            if asked:
                time.sleep(0.3)
                ctx.screenshot("network-question")
                ctx.pad.tap(answer)
            if not ctx.sup.wait_state("running", m, 20):
                return bool(asked), None
            launch = [e for e in ctx.sup_events(t) if e["kind"] == "launch"]
            close_from_home(ctx)
            return bool(asked), (launch[-1].get("cmd") if launch else None)

        asked, cmd = run("b")  # Not now
        out["first_start_asks"] = asked
        out["not_now_plays_offline"] = bool(cmd and "--no-net" in cmd)
        out["answer_kept"] = (ctx.sup.call("game", id=gid).get("game") or {}).get("network") == "deny"
        asked, cmd = run("b")
        out["asks_once"] = asked is False and bool(cmd and "--no-net" in cmd)
        # Game info, from the tile's Options: Play, then Allow network.
        at = to_tile(ctx, gid)
        ctx.pad.tap("start")
        time.sleep(0.3)
        t = ctx.pad.tap("a")  # Game info, first on a game that isn't suspended
        opened = ctx.wait_launcher("game_open", t, timeout=2, id=gid)
        time.sleep(0.3)
        ctx.pad.tap("down")
        time.sleep(0.2)
        t = ctx.pad.tap("a")
        allowed = ctx.wait_launcher("network_press", t, timeout=2, id=gid, allow=True)
        time.sleep(0.5)
        out["allowed_in_game_info"] = bool(at and opened and allowed) and (
            ctx.sup.call("game", id=gid).get("game") or {}).get("network") == "allow"
        ctx.pad.tap("b")  # back to All games
        time.sleep(0.3)
        ctx.pad.tap("b")  # home
        time.sleep(0.3)
        asked, cmd = run("b")
        out["allowed_plays_online"] = asked is False and bool(cmd) and "--no-net" not in cmd
    finally:
        ctx.ensure_idle()
        if gid:
            ctx.sup.call("remove", id=gid)
        host.close()
        ctx.pad.tap("b")
        time.sleep(0.2)
        ctx.pad.tap("b")
    out["passed"] = all(out.values())
    return out


def sc_play_anyway(ctx):
    """The failure block and Play anyway (milestone 011, through milestone
    014's screens): a library game that crashes at start, added by URL. A
    on its tile three times: three traps, and the supervisor blocks it; the
    fourth A is refused and the launcher says so. A on it then opens Game
    info, Play anyway first, which resets the count and starts it again.
    The game is removed after."""
    why = library_check(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    host = CartHost(ctx, "Bench Crash", "crash.wasc")
    gid, out = None, {}
    try:
        gid, err = add_game(ctx, host)
        if err:
            return {"passed": False, "error": err}
        at = to_tile(ctx, gid)
        if not at or at["at"] != at["index"]:
            return {"passed": False, "error": f"didn't reach its tile: {at}"}
        reasons = []
        for _ in range(3):  # the supervisor's --max-failures
            m = ctx.sup.mark()
            ctx.pad.tap("a")
            term = ctx.sup.wait_terminated(m, 20)
            reasons.append(term and term.get("reason"))
            ctx.sup.wait_state("idle", m, 5)
            time.sleep(1.0)  # All games, on its tile, painted again
        out["three_traps"] = reasons == ["trap"] * 3
        m = ctx.sup.mark()
        t = ctx.pad.tap("a")
        refused = ctx.sup.wait(lambda e: e.get("event") == "rejected" and e.get("game") == gid, m, 5)
        told = None
        for _ in range(100):
            told = next((e for e in ctx.launcher_events(t) if e["kind"] == "toast"
                         and "Play anyway" in e.get("text", "")), None)
            if told:
                break
            time.sleep(0.03)
        out["fourth_refused_and_said"] = bool(refused and refused.get("reason") == "repeated_failures" and told)
        time.sleep(0.5)
        t = ctx.pad.tap("a")  # blocked: Game info
        out["a_opens_game_info"] = bool(ctx.wait_launcher("game_open", t, timeout=2, id=gid))
        time.sleep(0.5)
        ctx.screenshot("play-anyway")
        m = ctx.sup.mark()
        t = ctx.pad.tap("a")  # Play anyway, first
        play = ctx.wait_launcher("play_press", t, timeout=2, id=gid)
        launched = ctx.sup.wait(lambda e: e.get("event") == "state" and e.get("state") == "launching", m, 10)
        term = ctx.sup.wait_terminated(m, 20)
        out["play_anyway_starts_it"] = bool(play and play.get("anyway") and launched
                                            and term and term.get("reason") == "trap")
    finally:
        ctx.ensure_idle()
        if gid:
            ctx.sup.call("reset_failures", game=gid)
            ctx.sup.call("remove", id=gid)
        host.close()
        ctx.pad.tap("b")
        time.sleep(0.2)
        ctx.pad.tap("b")
    out["passed"] = all(out.values())
    return out


def sc_pad_lost_pairing(ctx):
    """A pad lost mid-game (milestone 012, through milestone 014's
    screens): the supervisor suspends the game and the launcher shows home,
    the game first; with no controller left, the pairing screen comes over
    it after its grace and scans (any Bluetooth backend: on the Pi briefly,
    for real). The pad back, B closes the screen to home, the game still
    suspended and focused, and A resumes it."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher (milestone 014's home; the stand-in keeps the old Home menu)"}
    bt, why = bt_client(ctx, fake=False)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    session = pairing_session(bt)
    if session:  # open since before the bench's pad came: close it
        close_pairing(ctx, bt, session)
    r, ev = ctx.launch("probe.wasc")
    if not ev:
        return {"passed": False, "error": f"probe did not start: {r}"}
    time.sleep(1.0)
    out = {}
    m, t = ctx.sup.mark(), time.monotonic()
    ctx.pad.close()
    pad_gone = True
    try:
        paused = ctx.sup.wait_state("paused", m, 3)
        painted = ctx.wait_launcher("painted", t, timeout=3, state="paused")
        out["pad_lost_suspends"] = bool(paused and painted)
        out["home_painted_ms"] = ms(painted and painted["t"] - t)
        opened = ctx.wait_launcher("pair_open", t, timeout=15, why="no_controller", state="paused")
        out["pairing_over_the_game"] = bool(opened)
        out["opened_after_s"] = round(opened["t"] - t, 1) if opened else None
        time.sleep(1.0)
        out["scans"] = bool(pairing_session(bt))
        ctx.screenshot("pairing-over-suspended-game")
        ctx.pad = Pad()
        pad_gone = False
        t2 = ctx.pad.tap("b")
        closed = ctx.wait_launcher("pair_close", t2, timeout=3, state="paused")
        out["b_back_home"] = bool(closed and ctx.wait_launcher("screen", t2, timeout=1, screen="home"))
        time.sleep(0.5)
        out["nothing_scans_after"] = nothing_scans(bt, 1.0)
        m = ctx.sup.mark()
        t3 = ctx.pad.tap("a")  # the suspended game, first and focused
        out["a_resumes"] = bool(ctx.sup.wait_state("running", m, 3))
        press = ctx.wait_launcher("resume_press", t3, timeout=1)
        out["from_the_tile"] = bool(press and press.get("source") == "tile")
    finally:
        if pad_gone:
            ctx.pad = Pad()
        if pairing_session(bt):
            bt.call("pair_cancel")
        ctx.ensure_idle()
    out["passed"] = all(v for k, v in out.items() if k not in ("passed", "opened_after_s", "home_painted_ms"))
    return out


class FakePads:
    """fake_pads.py's server (uhid pads the real hid-playstation drives:
    a motion sensor that streams, and a silent mode that stops it, as a
    pad out of range or put into pairing mode does), in the venv that has
    hid-tools. A client of its socket, without importing it."""

    def __init__(self, ctx):
        venv = os.path.expanduser("~/couchmix/venv/bin/python")
        if not os.path.exists(venv) or not os.access("/dev/uhid", os.R_OK | os.W_OK):
            raise OSError("needs ~/couchmix/venv (hid-tools) and /dev/uhid (spike/pi/setup.sh)")
        self.path = os.path.join(os.path.dirname(ctx.args.socket), "couchmix-bench-fakepads.sock")
        self.proc = subprocess.Popen([venv, os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_pads.py"),
                                      "serve", "--socket", self.path],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 10
        while True:
            try:
                self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.s.connect(self.path)
                break
            except OSError:
                self.s.close()
                if time.monotonic() > deadline or self.proc.poll() is not None:
                    self.close()
                    raise OSError("fake_pads.py didn't start")
                time.sleep(0.1)
        self.f = self.s.makefile("r")

    def call(self, cmd, **kw):
        self.s.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        return json.loads(self.f.readline())

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def sc_pad_silent_pairing(ctx):
    """A pad that goes silent mid-game (milestone 015): put into pairing
    mode, turned off or out of range, a Bluetooth pad stops sending and
    stays connected until its link supervision timeout. The game is paused
    at once, as before (couchmix-input's watchdog, 0.5 s), and the pairing
    screen comes over it about 5 s after the silence began, without waiting
    for the kernel: under 10 s, where the 20 s timeout and the 3 s grace
    took about 15-23 s. A stall the 8BitDo has (up to 3.5 s) pauses the game
    but brings no pairing screen. The pad: a DualShock 4 made of uhid,
    driven by the real hid-playstation (fake_pads.py), its motion sensor
    streaming; the bench's own pad is unplugged first, so it's the only
    one."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput (it takes the bench's pad away, and puts it back)"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher (milestone 015's lost-pad screen)"}
    bt, why = bt_client(ctx, fake=False)
    if why:
        return {"skipped": why}
    try:
        pads = FakePads(ctx)
    except OSError as e:
        return {"skipped": str(e)}
    out = {}
    try:
        ctx.ensure_idle()
        session = pairing_session(bt)
        if session:
            close_pairing(ctx, bt, session)
        r = pads.call("add", id="lost", kind="ds4", mac="aa:bb:cc:00:15:01", rate_hz=250)
        if not r.get("ok"):
            return {"passed": False, "error": f"no fake pad: {r}"}
        time.sleep(2.0)  # numbered, and couchmix-input has seen it stream
        if ctx.pad:
            ctx.pad.close()
            ctx.pad = None
        time.sleep(1.0)
        r, ev = ctx.launch("probe.wasc")
        if not ev:
            return {"passed": False, "error": f"probe did not start: {r}"}
        time.sleep(1.5)

        # A stall: paused (as before), no pairing screen.
        m, t = ctx.sup.mark(), time.monotonic()
        pads.call("silent", id="lost", on=True)
        paused = ctx.sup.wait_state("paused", m, 3)
        out["stall_pauses_ms"] = ms(paused["t_recv"] - t) if paused else None
        time.sleep(max(0.0, 3.5 - (time.monotonic() - t)))
        pads.call("silent", id="lost", on=False)
        time.sleep(3.0)
        out["stall_paused"] = bool(paused)
        out["stall_no_pairing"] = not ctx.wait_launcher("pair_open", t, timeout=0.1)
        m = ctx.sup.mark()
        ctx.sup.call("resume", t=time.monotonic())
        out["resumed"] = bool(ctx.sup.wait_state("running", m, 3))
        time.sleep(1.5)

        # Silent for good: the pairing screen, timed from the silence.
        m, t = ctx.sup.mark(), time.monotonic()
        pads.call("silent", id="lost", on=True)
        paused = ctx.wait_launcher("painted", t, timeout=3, state="paused")
        out["silence_pauses"] = bool(paused)
        out["paused_after_s"] = round(paused["t"] - t, 2) if paused else None
        opened = ctx.wait_launcher("pair_open", t, timeout=15, why="no_controller", state="paused")
        out["pairing_after_s"] = round(opened["t"] - t, 2) if opened else None
        out["pairing_under_10_s"] = bool(opened and opened["t"] - t < 10)
        out["not_before_the_stalls"] = bool(opened and opened["t"] - t > 4.0)
        time.sleep(1.0)
        out["scans"] = bool(pairing_session(bt))
        ctx.screenshot("pairing-over-a-silent-pad")
        # Back: it talks again, and B (its ○) closes the screen.
        pads.call("silent", id="lost", on=False)
        time.sleep(1.0)
        t2 = time.monotonic()
        pads.call("press", id="lost", button="east")
        closed = ctx.wait_launcher("pair_close", t2, timeout=3)
        out["b_closes_it"] = bool(closed)
        if not closed and pairing_session(bt):
            bt.call("pair_cancel")
    finally:
        pads.call("remove", id="lost")
        pads.close()
        if ctx.pad is None:
            ctx.pad = Pad()
        if pairing_session(bt):
            bt.call("pair_cancel")
        ctx.ensure_idle()
    keep = ("passed", "stall_pauses_ms", "paused_after_s", "pairing_after_s")
    out["passed"] = all(v for k, v in out.items() if k not in keep)
    return out


# ─── milestone 016: living-room polish ────────────────────────────────────


def wake_screen(ctx):
    """The launcher dims after a while with no press (milestone 016), and
    the press that wakes it does nothing else. A check about to press
    something wakes it first, with a press the screens ignore anyway
    (select), and waits for it to say so."""
    if not ctx.pad:
        return False
    # From before the bench too: the screen may have gone dark before it
    # started. A launcher that started since is awake.
    last = [e for e in ctx.launcher_log.recent()
            if e["kind"] in ("screen_dim", "screen_off", "screen_wake", "launcher_start")]
    if not last or last[-1]["kind"] in ("screen_wake", "launcher_start"):
        return False
    t = ctx.pad.tap("select")
    return bool(ctx.wait_launcher("screen_wake", t, timeout=3))


def leave_pairing_screen(ctx):
    """The pairing screen a run without a pad left up (it stays until it's
    closed, however many pads connect): B, back to home."""
    screens = [e for e in ctx.launcher_log.recent() if e["kind"] in ("screen", "launcher_start")]
    if not ctx.pad or not screens or screens[-1].get("screen") != "pairing":
        return False
    t = ctx.pad.tap("b")
    return bool(ctx.wait_launcher("screen", t, timeout=3, screen="home"))


def leave_whos(ctx):
    """Who's playing, if it's up, left as the profile playing: the focus
    to the first avatar, along to the one playing, then A. Its focus isn't
    always on the one playing (back over the pairing screen it's where it
    was left), and A on another would switch profiles."""
    screens = [e for e in ctx.launcher_log.recent() if e["kind"] in ("screen", "launcher_start")]
    if not ctx.pad or not screens or screens[-1].get("screen") != "whos":
        return False
    ids = [p["id"] for p in ctx.sup.call("profiles").get("profiles") or []]
    active = ctx.sup.call("status").get("profile")
    if active not in ids:
        return False
    for _ in ids:
        ctx.pad.tap("left")
        time.sleep(0.15)
    for _ in range(ids.index(active)):
        ctx.pad.tap("right")
        time.sleep(0.15)
    t = ctx.pad.tap("a")
    return bool(ctx.wait_launcher("screen", t, timeout=3, screen="home"))


def launcher_pid(ctx):
    starts = [e for e in read_jsonl(ctx.launcher_log.path) if e["kind"] == "launcher_start"]
    return starts[-1].get("pid") if starts else None


def cpu_s(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().rsplit(")", 1)[1].split()
        return (int(parts[11]) + int(parts[12])) / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError):
        return None


def dpms():
    """{connector: On|Off} for the connected outputs, from DRM's sysfs."""
    out = {}
    for d in sorted(os.listdir("/sys/class/drm")) if os.path.isdir("/sys/class/drm") else ():
        try:
            with open(f"/sys/class/drm/{d}/status") as f:
                if f.read().strip() != "connected":
                    continue
            with open(f"/sys/class/drm/{d}/dpms") as f:
                out[d] = f.read().strip()
        except OSError:
            continue
    return out


def wlopm_says():
    if not shutil.which("wlopm"):
        return None
    r = subprocess.run(["wlopm"], capture_output=True, text=True)
    return r.stdout.strip() or r.stderr.strip()


def sc_screen_sleep(ctx):
    """The screen dims, then goes off, with nobody pressing anything
    (milestone 016), on a short timer set through couchmix-system the way a
    tool would (20 s, dimming at 8): the launcher freezes on the veil's
    last frame and draws nothing more, couchmix-system turns the output off
    through wlopm (the DRM connector's DPMS says Off), and a press on the
    pad wakes it, turning the output on, and does nothing else (home's
    focus stays). The setting is put back after."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher"}
    path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-system.sock")
    try:
        system = Sup(path, timeout=3)
        before = (system.call("status").get("display") or {}).get("screen") or {}
    except (OSError, TimeoutError) as e:
        return {"skipped": f"needs couchmix-system ({e})"}
    ctx.ensure_idle()
    wake_screen(ctx)
    leave_pairing_screen(ctx)
    leave_whos(ctx)
    out, pid = {}, launcher_pid(ctx)
    try:
        # On home's row, not at its right end, so the right after the
        # waking one has somewhere to go: an earlier check can leave the
        # focus on the gear, where right does nothing.
        ctx.pad.tap("down")
        ctx.pad.tap("left")
        time.sleep(0.3)
        ctx.pad.tap("select")  # a press now: the timer counts from here
        t = time.monotonic()
        r = system.call("set_screen_off", seconds=20, dim_seconds=8)
        if not r.get("ok"):
            return {"passed": False, "error": f"set_screen_off: {r}"}
        dim = ctx.wait_launcher("screen_dim", t, timeout=12)
        frozen = ctx.wait_launcher("frozen", t, timeout=3, why="sleep")
        out["dim_after_s"] = dim and dim["after_s"]
        cpu0 = cpu_s(pid)
        time.sleep(5)
        cpu1 = cpu_s(pid)
        out["dim_cpu_pct"] = round((cpu1 - cpu0) / 5 * 100, 2) if cpu0 is not None and cpu1 is not None else None
        ctx.screenshot("screen-dim")
        off = ctx.wait_launcher("screen_off", t, timeout=15)
        out["off_after_s"] = off and off["after_s"]
        time.sleep(1.5)  # the black frame, then couchmix-system's wlopm
        out["dpms_off"] = dpms()
        out["wlopm_off"] = wlopm_says()
        ctx.screenshot("screen-off")  # grim has nothing to copy from an output that's off
        time.sleep(2)
        t_wake = ctx.pad.tap("right")
        woke = ctx.wait_launcher("screen_wake", t_wake, timeout=3)
        time.sleep(1.5)
        out["woke_from"] = woke and woke.get("from")
        out["waking_press_moved_focus"] = any(e["kind"] == "focus_moved" for e in ctx.launcher_events(t_wake))
        out["dpms_on"] = dpms()
        out["wlopm_on"] = wlopm_says()
        slept = [e for e in ctx.launcher_events(t) if e["kind"] == "slept"]
        out["slept"] = [{"s": e["seconds"], "frames": e["frames"], "drawn": e["drawn"]} for e in slept]
        out["hidden_frames"] = len([e for e in ctx.launcher_events(t) if e["kind"] == "hidden_frame"])
        ctx.screenshot("screen-awake")
        # With two profiles or more, waking from off brings up Who's
        # playing, focused on the one playing: the next press moves along
        # the avatars, whichever way there's room.
        whos = ctx.wait_launcher("whos_open", t_wake, timeout=0.5, why="wake")
        out["woke_to_whos"] = bool(whos)
        step = "right"
        if whos:
            ids = [p["id"] for p in ctx.sup.call("profiles").get("profiles") or []]
            active = ctx.sup.call("status").get("profile")
            if active in ids and ids.index(active) == len(ids) - 1:
                step = "left"
        t_next = ctx.pad.tap(step)
        out["next_press_acts"] = bool(ctx.wait_launcher("focus_moved", t_next, timeout=2))
        if whos:
            leave_whos(ctx)
        else:
            ctx.pad.tap("left")
    finally:
        system.call("set_screen_off", seconds=before.get("off_s", 900), dim_seconds=before.get("dim_s"))
    power_ok = (out["dpms_off"] and all(v == "Off" for v in out["dpms_off"].values())
                and all(v == "On" for v in out["dpms_on"].values())) if out["dpms_off"] else None
    out["output_off_and_on"] = power_ok
    ok = (dim and frozen and 7 <= dim["after_s"] <= 10 and off and 19 <= off["after_s"] <= 22
          and out["dim_cpu_pct"] is not None and out["dim_cpu_pct"] < 1.0
          and out["woke_from"] == "off" and not out["waking_press_moved_focus"] and out["next_press_acts"]
          and len(slept) == 2 and all(s["drawn"] == 0 and s["frames"] <= 1 for s in out["slept"])
          and not out["hidden_frames"] and power_ok is not False)
    return {"passed": bool(ok), "metrics": out}


def sc_launch_cancel(ctx):
    """B on the starting screen cancels a slow launch (milestone 016): the
    bench's slow cart, two billion steps in wc_init. The supervisor stops
    it (SIGTERM, then a kill if it won't go), it never comes to the front, it ends "cancelled", its failure count
    doesn't move, and home is painted again."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher (the stand-in has no starting screen)"}
    ctx.ensure_idle()
    wake_screen(ctx)
    time.sleep(1.0)
    cart = "zz-slow-cancel.wasc"
    path = os.path.join(ctx.args.carts, cart)
    with open(path, "wb") as f:
        f.write(slow_cart(2_000_000_000))
    out = {}
    try:
        ctx.sup.call("reset_failures", cart=cart)
        before = failures(ctx, cart)
        m = ctx.sup.mark()
        t = time.monotonic()
        r = ctx.sup.call("launch", cart=cart)
        if not r.get("ok"):
            return {"passed": False, "error": f"{cart} did not start: {r}"}
        shown = ctx.wait_launcher("launch_shown", t, timeout=6)
        out["starting_screen_after_s"] = round(shown["t"] - t, 2) if shown else None
        time.sleep(0.5)
        ctx.screenshot("starting-b-cancel")
        t_b = ctx.pad.tap("b")
        term = ctx.sup.wait_terminated(m, 10)
        idle = ctx.sup.wait_state("idle", m, 5)
        painted = ctx.wait_launcher("painted", t_b, timeout=3, state="idle")
        states = [e.get("state") for e in ctx.sup.events[m:] if e.get("event") == "state"]
        kills = [e for e in ctx.sup_events(t_b) if e["kind"] == "kill"]
        out.update(reason=term and term.get("reason"), states=states,
                   kills=[(k.get("reason"), k.get("sig")) for k in kills],
                   b_to_idle_ms=ms(idle["t_recv"] - t_b) if idle else None,
                   failures_before=before, failures_after=failures(ctx, cart),
                   launcher_cancel=bool(ctx.wait_launcher("launch_cancel", t_b, timeout=1)),
                   toasts=[e["text"] for e in ctx.launcher_events(t_b) if e["kind"] == "toast"])
        ctx.screenshot("cancelled-home")
        ok = (shown and out["reason"] == "cancelled" and idle and painted and "running" not in states
              and out["failures_after"] == before and out["launcher_cancel"] and not out["toasts"])
    finally:
        os.remove(path)
        ctx.sup.call("reset_failures", cart=cart)
    return {"passed": bool(ok), "metrics": out}


def sc_pad_test(ctx):
    """Settings > Controllers > the bench's pad (by cable: A opens its
    test, milestone 016). Every button, both sticks and both triggers show
    on the test screen (its test_input records); Home, Start and a tap of
    B there do nothing (milestone 018: B lights up like any button); the
    triggers drive the pad's motors in couchmix-input (its "motors"
    records; the uinput pad has none to feel, so SDL just says no); B held
    2 s leaves, back on the pad's row."""
    why = library_check(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    wake_screen(ctx)
    leave_pairing_screen(ctx)
    time.sleep(0.5)
    pad, out = ctx.pad, {}
    input_log = Log(os.path.join(ctx.res, "input.jsonl"))  # couchmix-input's, from here on: its motors
    pad.tap("up")  # the top bar: the gear (focused last) or the avatar
    time.sleep(0.2)
    pad.tap("right")
    time.sleep(0.2)
    t = pad.tap("a")
    if not ctx.wait_launcher("screen", t, timeout=3, screen="settings"):
        return {"passed": False, "error": "Settings didn't open"}
    for b in ("down", "down", "a", "down", "down"):  # Controllers, in among them, past Pair and the order
        pad.tap(b)
        time.sleep(0.2)
    t = pad.tap("a")
    opened = ctx.wait_launcher("test_open", t, timeout=3, key=pad.key)
    if not opened:
        for _ in range(4):
            pad.tap("b")
            time.sleep(0.2)
        return {"passed": False, "error": "the test screen didn't open on the bench's pad"}
    time.sleep(0.5)
    ctx.screenshot("pad-test")
    seen = {}
    inputs = [("a", "a", None), ("b", "b", None), ("x", "x", None), ("y", "y", None), ("lb", "lb", None),
              ("rb", "rb", None),
              ("select", "back", None), ("start", "start", None), ("home", "guide", None),
              ("ls", "ls", None), ("rs", "rs", None), ("up", "up", None), ("down", "down", None),
              ("left", "left", None), ("right", "right", None),
              ("lstick_left", None, ("lx", -1)), ("lstick_down", None, ("ly", 1)),
              ("rstick_right", None, ("rx", 1)), ("rstick_up", None, ("ry", -1)),
              ("lt", None, ("lt", 1)), ("rt", None, ("rt", 1))]
    for name, button, axis in inputs:
        t = time.monotonic()
        pad.down(name)
        hit = None
        deadline = time.monotonic() + 2
        while not hit and time.monotonic() < deadline:
            for e in ctx.launcher_events(t):
                if e["kind"] == "test_input" and (button in e["held"] if button else
                                                  (e["axes"] or {}).get(axis[0]) == axis[1]):
                    hit = e
            time.sleep(0.03)
        if name == "lt":
            pad.down("rb")  # one held while the trigger is too, for the shot
            time.sleep(0.3)
            ctx.screenshot("pad-test-held")
            pad.up("rb")
        pad.up(name)
        seen[name] = bool(hit)
        time.sleep(0.15)
    out["shown"] = seen
    closed = [e for e in ctx.launcher_events(opened["t"]) if e["kind"] == "test_close"]
    out["home_start_and_b_did_nothing"] = not closed and ctx.sup.call("status").get("state") == "idle"
    # The triggers drove the motors (couchmix-input's records).
    motors = [e for e in input_log.read(opened["t"]) if e["kind"] == "motors"]
    out["triggers_drove_the_motors"] = (any(e["on"] and e["low"] and not e["high"] for e in motors)
                                        and any(e["on"] and e["high"] and not e["low"] for e in motors)
                                        and not motors[-1]["on"]) if motors else False
    t = time.monotonic()
    pad.down("b")
    time.sleep(1.2)
    out["still_there_at_1_2_s"] = not ctx.wait_launcher("test_close", t, timeout=0.05)
    left = ctx.wait_launcher("test_close", t, timeout=2.5, why="held")
    pad.up("b")
    out["b_held_leaves_s"] = round(left["t"] - t, 2) if left else None
    for _ in range(2):
        pad.tap("b")
        time.sleep(0.2)
    ok = (all(seen.values()) and out["home_start_and_b_did_nothing"] and out["triggers_drove_the_motors"]
          and out["still_there_at_1_2_s"] and left and 1.8 <= out["b_held_leaves_s"] <= 2.6)
    return {"passed": bool(ok), "metrics": out}


def sc_network_screen(ctx):
    """Settings > Network (milestone 018), only looked at: the bench's pad
    brings the section into view, the launcher asks couchmix-system for a
    scan, and couchmix-system's state names the Wi-Fi network that nmcli
    itself says is in use, with a list of what's nearby. No row is pressed:
    nothing is joined, forgotten or changed."""
    if not ctx.pad:
        return {"skipped": "needs --pad uinput"}
    if not ctx.qt_launcher():
        return {"skipped": "needs the Qt launcher"}
    path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-system.sock")
    try:
        system = Sup(path, timeout=3)
        st = system.call("network")
    except (OSError, TimeoutError) as e:
        return {"skipped": f"needs couchmix-system ({e})"}
    if not st.get("ok") or not (st.get("network") or {}).get("available"):
        return {"skipped": f"couchmix-system has no NetworkManager ({(st.get('network') or {}).get('error')})"}
    ctx.ensure_idle()
    wake_screen(ctx)
    leave_pairing_screen(ctx)
    pad, out = ctx.pad, {}
    pad.tap("up")
    time.sleep(0.2)
    pad.tap("right")
    time.sleep(0.2)
    t = pad.tap("a")
    if not ctx.wait_launcher("screen", t, timeout=3, screen="settings"):
        return {"passed": False, "error": "Settings didn't open"}
    for _ in range(3):  # Display, Sound, Controllers, Network
        pad.tap("down")
        time.sleep(0.2)
    scan = ctx.wait_launcher("wifi_scan_sent", t, timeout=3)
    out["scan_asked"] = bool(scan)
    net = {}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        net = system.call("network").get("network") or {}
        if net.get("scanned") and not net.get("scanning"):
            break
        time.sleep(0.5)
    r = subprocess.run(["nmcli", "-t", "-f", "IN-USE,SSID", "dev", "wifi", "list", "--rescan", "no"],
                       capture_output=True, text=True, timeout=15)
    in_use = next((ln[2:].replace("\\:", ":") for ln in r.stdout.splitlines() if ln.startswith("*:")), None)
    wifi = net.get("wifi") or {}
    out.update(ssid=wifi.get("ssid"), nmcli_ssid=in_use, signal=wifi.get("signal"),
               connectivity=net.get("connectivity"), networks=len(net.get("networks") or []),
               ethernet=net.get("ethernet"))
    ctx.screenshot("network-screen")
    pad.tap("b")  # back to home: the sections, then the gear
    time.sleep(0.3)
    pad.tap("b")
    time.sleep(0.3)
    ok = scan and wifi.get("ssid") == in_use and (in_use is None or out["networks"] > 0)
    return {"passed": bool(ok), "metrics": out}


def sc_playtime(ctx):
    """Playtime (milestone 016): probe as a library game, in front 65 s,
    Home (suspended 15 s, which doesn't count), resumed for 60 s; then the
    supervisor killed and started again by systemd (or, without it, Close
    game); then 10 s more and Quit. The record's playtime_s is right to the
    minute at each step against the running time in events.jsonl. About
    three minutes."""
    why = library_check(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    wake_screen(ctx)
    host = CartHost(ctx, "Bench Playtime", "probe.wasc")
    gid, out = None, {}
    try:
        gid, err = add_game(ctx, host)
        if err:
            return {"passed": False, "error": err}

        def stored():
            return (ctx.sup.call("game", id=gid).get("game") or {}).get("playtime_s")

        def running_s(since):
            """Time in "running" for gid since then, from the state records."""
            total, start = 0.0, None
            for e in ctx.sup_events(since):
                if e["kind"] != "state":
                    continue
                if e.get("state") == "running" and e.get("game") == gid:
                    start = start or e["t"]
                elif start is not None:
                    total, start = total + e["t"] - start, None
            return total + (time.monotonic() - start if start is not None else 0.0)

        t0 = time.monotonic()
        m = ctx.sup.mark()
        ctx.sup.call("launch", game=gid)
        if not ctx.sup.wait_state("running", m, 20):
            return {"passed": False, "error": "it didn't start"}
        time.sleep(65)
        m = ctx.sup.mark()
        ctx.pad.tap("home")
        ctx.sup.wait_state("paused", m, 3)
        time.sleep(15)
        out["after_home"] = (stored(), round(running_s(t0), 1))
        m = ctx.sup.mark()
        ctx.pad.tap("home")  # resume
        ctx.sup.wait_state("running", m, 3)
        time.sleep(60)
        true = running_s(t0)
        if ctx.systemd():
            kill_supervisor(ctx)
            out["across"] = "supervisor_kill"
        else:
            close_from_home(ctx)
            out["across"] = "close_game"
        out["after_restart"] = (stored(), round(true, 1))
        m = ctx.sup.mark()
        t1 = time.monotonic()
        ctx.sup.call("launch", game=gid)
        ctx.sup.wait_state("running", m, 20)
        time.sleep(10)
        m = ctx.sup.mark()
        ctx.sup.call("quit")
        ctx.sup.wait_state("idle", m, 10)
        true_end = true + running_s(t1)
        out["after_quit"] = (stored(), round(true_end, 1))
    finally:
        ctx.ensure_idle()
        if gid:
            ctx.sup.call("remove", id=gid)
        host.close()

    def minutes(pair):
        s, t = pair
        return isinstance(s, (int, float)) and int(s // 60) == int(t // 60)

    ok = all(minutes(out[k]) for k in ("after_home", "after_restart", "after_quit"))
    # After a restart the time since the last whole minute is lost; after
    # Home and Quit it's all there.
    ok = ok and abs(out["after_home"][0] - out["after_home"][1]) < 2 and abs(out["after_quit"][0] - (
        out["after_restart"][0] + out["after_quit"][1] - out["after_restart"][1])) < 2
    return {"passed": bool(ok), "metrics": out}


# ─── milestone 017: profiles ──────────────────────────────────────────────

FIXTURES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures")
SAVECART_MAGIC = 0x5A5EDA7A  # savecart's save: this, then the frames it has counted


def savecart_count(path):
    """The frames savecart's save at path has counted, or None (no save)."""
    try:
        with open(path, "rb") as f:
            data = f.read(8)
    except OSError:
        return None
    if len(data) < 8:
        return None
    magic, n = struct.unpack("<II", data)
    return n if magic == SAVECART_MAGIC else None


def file_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def profiles_check(ctx):
    """Why a profiles check can't run, or None."""
    why = library_check(ctx)
    if why:
        return why
    if not ctx.sup.call("profiles").get("ok"):
        return "needs a supervisor with profiles (milestone 017)"
    return None


class BenchProfiles:
    """The profiles as the check found them, and a second one of the
    bench's for it (from a run cut short too: its name is the bench's). On
    close the bench's go, through the supervisor if the check didn't take
    them, and the profile that was playing plays again."""

    # The bench's own names: a leftover is deleted, saves and all, by its
    # exact name, never someone's that only starts the same way.
    NAMES = ("Bench Two", "Bench Gone", "Bench Who")

    def __init__(self, ctx, name):
        assert name in self.NAMES, name
        self.ctx = ctx
        for p in ctx.sup.call("profiles")["profiles"]:
            if p["name"] in self.NAMES:
                ctx.sup.call("delete_profile", id=p["id"])
        said = ctx.sup.call("profiles")
        self.first = said["active"]
        self.before = [p["id"] for p in said["profiles"]]
        r = ctx.sup.call("add_profile", name=name, color=5)
        if not r.get("ok"):
            raise RuntimeError(f"add_profile: {r}")
        self.other = r["id"]

    def close(self):
        sup = self.ctx.sup
        self.ctx.ensure_idle()
        if sup.call("status").get("profile") != self.first:
            sup.call("set_profile", id=self.first)
        for p in sup.call("profiles").get("profiles") or []:
            if p["id"] not in self.before:
                sup.call("delete_profile", id=p["id"])


def to_home_row(ctx):
    """Home's row with the focus on it, from wherever an earlier check left
    the launcher (Settings, the top bar)."""
    wake_screen(ctx)
    leave_pairing_screen(ctx)
    for _ in range(3):
        screens = [e for e in ctx.launcher_log.recent() if e["kind"] in ("screen", "launcher_start")]
        if not screens or screens[-1].get("screen") in (None, "home"):
            break
        if screens[-1].get("screen") == "whos":
            leave_whos(ctx)  # it takes only A
        else:
            ctx.pad.tap("b")
        time.sleep(0.3)
    ctx.pad.tap("down")
    time.sleep(0.3)


def menu_choose(ctx, kind, pid=None):
    """On the pad: up to the avatar, A for the profile menu, then down or
    up to a profile (pid), Add profile or Edit profile (kind), and A. The
    menu's open record, or None."""
    to_home_row(ctx)
    t = ctx.pad.tap("up")
    e = ctx.wait_launcher("focus_moved", t, timeout=1, screen="home")
    if e and e.get("to") == "gear":
        ctx.pad.tap("left")
        time.sleep(0.2)
    t = ctx.pad.tap("a")
    opened = ctx.wait_launcher("profile_menu_open", t, timeout=2)
    if not opened:
        return None
    said = ctx.sup.call("profiles")
    ids = [p["id"] for p in said["profiles"]]
    rows = ids + (["add"] if len(ids) < said.get("max", 8) else []) + ["edit"]
    want = rows.index(pid if kind == "profile" else kind)
    at = ids.index(said["active"])
    for _ in range(abs(want - at)):
        ctx.pad.tap("down" if want > at else "up")
        time.sleep(0.15)
    ctx.pad.tap("a")
    time.sleep(0.3)
    return opened


def switch_on_pad(ctx, pid):
    """The profile menu, pid's row, A: the launcher's profile record."""
    t = time.monotonic()
    if not menu_choose(ctx, "profile", pid):
        return None
    return ctx.wait_launcher("profile", t, timeout=3, id=pid, ours=True)


def play_savecart(ctx, gid, seconds):
    """gid played for seconds, then Quit (it saves): the terminated event."""
    m = ctx.sup.mark()
    r = ctx.sup.call("launch", game=gid)
    if not r.get("ok") or not ctx.sup.wait_state("running", m, 20):
        return None
    time.sleep(seconds)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    term = ctx.sup.wait_terminated(m, 15)
    ctx.sup.wait_state("idle", m, 5)
    return term


def played(ctx):
    """The library's games the profile playing has played, most recent
    first: home's recent order."""
    games = [g for g in ctx.sup.call("library").get("games") or [] if g.get("last_played")]
    return [g["id"] for g in sorted(games, key=lambda g: -g["last_played"])]


def game_rec(ctx, gid):
    return ctx.sup.call("game", id=gid).get("game") or {}


def bench_savecart(ctx, name):
    host = CartHost(ctx, name, os.path.join(FIXTURES, "savecart.wasc"))
    gid, err = add_game(ctx, host)
    return host, gid, err


def drop_savecart(ctx, host, gid, save_dirs):
    """The bench's savecart removed, and its saves with it: a game added for
    the check, whose id no one else's has."""
    ctx.ensure_idle()
    if gid:
        ctx.sup.call("remove", id=gid)
        for d in save_dirs:
            for f in os.listdir(d) if d and os.path.isdir(d) else ():
                if f.startswith(gid + ".sav"):
                    os.remove(os.path.join(d, f))
    host.close()


def sc_profiles(ctx):
    """Two profiles, each with its own save for the same game (milestone
    017): savecart, which counts its frames into its save, played 4 s by
    the profile playing, then (switched to on the pad, through the avatar's
    menu) 1.5 s by a second one, which starts from no save; the first's
    save is untouched meanwhile. Switched back on the pad, the first
    carries on from its own count. Each profile's playtime, last played
    and save path are its own, and so is home's recent order: the second
    has played nothing before, then only this."""
    why = profiles_check(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    bp = BenchProfiles(ctx, "Bench Two")
    host, gid, out, dirs = None, None, {}, []
    try:
        host, gid, err = bench_savecart(ctx, "Bench Saves")
        if err:
            return {"passed": False, "error": err}
        a = game_rec(ctx, gid)
        save_a = a.get("save_path")
        dirs.append(os.path.dirname(save_a))
        play_savecart(ctx, gid, 4)
        a1 = game_rec(ctx, gid)
        out["first"] = {"count": savecart_count(save_a), "playtime_s": a1.get("playtime_s")}
        before = file_bytes(save_a)
        sw = switch_on_pad(ctx, bp.other)
        out["switched_on_the_pad"] = bool(sw)
        b0 = game_rec(ctx, gid)
        save_b = b0.get("save_path")
        dirs.append(os.path.dirname(save_b or ""))
        out["second_before"] = {"has_save": b0.get("has_save"), "playtime_s": b0.get("playtime_s"),
                                "last_played": b0.get("last_played")}
        out["second_played"] = played(ctx)
        launch_at = time.monotonic()
        play_savecart(ctx, gid, 1.5)
        launch = [e for e in ctx.sup_events(launch_at) if e["kind"] == "launch"]
        b1 = game_rec(ctx, gid)
        out["second"] = {"count": savecart_count(save_b), "playtime_s": b1.get("playtime_s"),
                         "save_arg": launch[-1].get("save") if launch else None}
        out["first_untouched"] = file_bytes(save_a) == before
        out["second_played_after"] = played(ctx)
        sw = switch_on_pad(ctx, bp.first)
        out["switched_back"] = bool(sw)
        a2 = game_rec(ctx, gid)
        out["first_again"] = {"playtime_s": a2.get("playtime_s"), "save_path": a2.get("save_path")}
        play_savecart(ctx, gid, 2)
        out["first_after"] = savecart_count(save_a)
        ok = (out["switched_on_the_pad"] and out["switched_back"] and save_a and save_b and save_a != save_b
              and os.path.dirname(save_b).endswith(bp.other)
              and out["first"]["count"] and out["second"]["count"] is not None
              and out["second"]["count"] < out["first"]["count"]
              and out["first_after"] > out["first"]["count"]
              and out["first_untouched"] and not out["second_before"]["has_save"]
              and not out["second_before"]["playtime_s"] and not out["second_before"]["last_played"]
              and out["second"]["save_arg"] == save_b
              and 0 < out["second"]["playtime_s"] < out["first"]["playtime_s"]
              and out["first_again"] == {"playtime_s": a1.get("playtime_s"), "save_path": save_a}
              and out["second_played"] == [] and out["second_played_after"] == [gid])
        out["saves"] = {"first": save_a, "second": save_b}
    finally:
        bp.close()
        if host:
            drop_savecart(ctx, host, gid, dirs)
    return {"passed": bool(ok), "metrics": out}


def sc_profile_delete(ctx):
    """Deleting a profile (milestone 017) removes only its saves: savecart
    saved by the first profile and by a second one, then the second deleted
    on the pad (Edit profile, Delete profile, its question starting on
    Cancel, left to Delete, A). Its saves directory goes; the first's save,
    playtime and last played are as they were, and it plays again."""
    why = profiles_check(ctx)
    if why:
        return {"skipped": why}
    ctx.ensure_idle()
    bp = BenchProfiles(ctx, "Bench Gone")
    host, gid, out, dirs = None, None, {}, []
    try:
        host, gid, err = bench_savecart(ctx, "Bench Delete")
        if err:
            return {"passed": False, "error": err}
        play_savecart(ctx, gid, 2)
        a = game_rec(ctx, gid)
        save_a = a["save_path"]
        dirs.append(os.path.dirname(save_a))
        before = (file_bytes(save_a), a.get("playtime_s"), a.get("last_played"))
        ctx.sup.call("set_profile", id=bp.other)
        play_savecart(ctx, gid, 2)
        save_b = game_rec(ctx, gid)["save_path"]
        gone_dir = os.path.dirname(save_b)
        out["second_saved"] = savecart_count(save_b) is not None
        t = time.monotonic()
        menu_choose(ctx, "edit")
        opened = ctx.wait_launcher("profile_form_open", t, timeout=2, id=bp.other, deletable=True)
        ctx.pad.tap("up")  # the colour row
        time.sleep(0.2)
        for _ in range(9):
            ctx.pad.tap("right")
            time.sleep(0.08)
        t = ctx.pad.tap("a")
        asked = ctx.wait_launcher("confirm_open", t, timeout=2, cmd="delete_profile")
        time.sleep(0.4)
        ctx.screenshot("delete-profile-asks")
        ctx.pad.tap("left")
        time.sleep(0.2)
        t = ctx.pad.tap("a")
        pressed = ctx.wait_launcher("delete_profile_press", t, timeout=2, id=bp.other)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and os.path.exists(gone_dir):
            time.sleep(0.1)
        said = ctx.sup.call("profiles")
        a2 = game_rec(ctx, gid)
        out.update(form_opened=bool(opened), asked=bool(asked), deleted_on_the_pad=bool(pressed),
                   its_saves_gone=not os.path.exists(gone_dir),
                   first_untouched=(file_bytes(save_a), a2.get("playtime_s"), a2.get("last_played")) == before,
                   profiles=[p["id"] for p in said.get("profiles") or []], active=said.get("active"),
                   toasts=[e["text"] for e in ctx.launcher_events(t) if e["kind"] == "toast"])
        count = savecart_count(save_a)
        play_savecart(ctx, gid, 1)
        out["first_plays_on"] = (savecart_count(save_a) or 0) > (count or 0)
        ok = (opened and asked and pressed and out["second_saved"] and out["its_saves_gone"]
              and out["first_untouched"] and out["profiles"] == bp.before and out["active"] == bp.before[0]
              and out["first_plays_on"])
    finally:
        bp.close()
        if host:
            drop_savecart(ctx, host, gid, dirs)
    return {"passed": bool(ok), "metrics": out}


def sc_whos_playing(ctx):
    """Who's playing (milestone 017), with two profiles: after a reboot
    (as the launcher sees one: its runtime directory's mark gone, and the
    launcher started again by systemd) it comes up with the profile
    playing focused, and one A carries on; after the screen has been off
    (a 20 s timer through couchmix-system), the press that wakes it brings
    it up and does nothing else, and A on the other profile switches."""
    why = profiles_check(ctx)
    if why:
        return {"skipped": why}
    path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-system.sock")
    try:
        system = Sup(path, timeout=3)
        before = (system.call("status").get("display") or {}).get("screen") or {}
    except (OSError, TimeoutError) as e:
        return {"skipped": f"needs couchmix-system ({e})"}
    ctx.ensure_idle()
    bp = BenchProfiles(ctx, "Bench Who")
    out = {}
    try:
        if ctx.systemd():
            mark = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-whos-playing")
            if os.path.exists(mark):
                os.remove(mark)
            t = time.monotonic()
            subprocess.run(["systemctl", "--user", "restart", "couchmix-launcher.service"])
            boot = ctx.wait_launcher("whos_open", t, timeout=20, why="boot")
            ctx.wait_launcher("first_content", t, timeout=10)
            time.sleep(1.0)
            ctx.screenshot("whos-playing-boot")
            t = ctx.pad.tap("a")
            home = ctx.wait_launcher("screen", t, timeout=2, screen="home")
            out["boot"] = {"shown": bool(boot), "focus": boot and boot.get("focus"), "a_home": bool(home),
                           "profile": ctx.sup.call("status").get("profile")}
            out["boot_ok"] = bool(boot and boot.get("focus") == bp.first and home
                                  and out["boot"]["profile"] == bp.first)
        else:
            out["boot"] = "skipped: needs the systemd user services to start the launcher again"
            out["boot_ok"] = True
        to_home_row(ctx)
        ctx.pad.tap("select")  # a press now: the timer counts from here
        t = time.monotonic()
        system.call("set_screen_off", seconds=20, dim_seconds=8)
        off = ctx.wait_launcher("screen_off", t, timeout=25)
        time.sleep(1.5)
        t_wake = ctx.pad.tap("a")
        woke = ctx.wait_launcher("screen_wake", t_wake, timeout=3)
        shown = ctx.wait_launcher("whos_open", t_wake, timeout=3, why="wake")
        time.sleep(1.0)
        ctx.screenshot("whos-playing-wake")
        out["wake"] = {"off": bool(off), "woke_from": woke and woke.get("from"), "shown": bool(shown),
                       "focus": shown and shown.get("focus"),
                       "waking_press_did_nothing_else": ctx.sup.call("status").get("state") == "idle"
                       and not ctx.wait_launcher("profile_press", t_wake, timeout=0.5)}
        system.call("set_screen_off", seconds=before.get("off_s", 900), dim_seconds=before.get("dim_s"))
        said = ctx.sup.call("profiles")
        ids = [p["id"] for p in said["profiles"]]
        steps = ids.index(bp.other) - ids.index(bp.first)
        for _ in range(abs(steps)):
            ctx.pad.tap("right" if steps > 0 else "left")
            time.sleep(0.15)
        t = ctx.pad.tap("a")
        sw = ctx.wait_launcher("profile", t, timeout=3, id=bp.other, ours=True)
        out["wake"]["chose_the_other"] = bool(sw) and ctx.sup.call("status").get("profile") == bp.other
        ok = out["boot_ok"] and off and woke and woke.get("from") == "off" and shown \
            and shown.get("focus") == bp.first and out["wake"]["waking_press_did_nothing_else"] \
            and out["wake"]["chose_the_other"]
    finally:
        system.call("set_screen_off", seconds=before.get("off_s", 900), dim_seconds=before.get("dim_s"))
        bp.close()
        to_home_row(ctx)
    return {"passed": bool(ok), "metrics": out}


CHECKS = [
    ("home_resume_sigstop", lambda c: sc_home_resume(c, "sigstop")),
    ("home_resume_coop", lambda c: sc_home_resume(c, "coop")),
    ("stale_input_sigstop", lambda c: sc_stale_input(c, "sigstop")),
    ("stale_input_coop", lambda c: sc_stale_input(c, "coop")),
    ("background_input", sc_background_input),
    ("home_library_resume", sc_home_library_resume),
    ("options_close", sc_options_close),
    ("paused_not_hung_sigstop", lambda c: sc_paused_not_hung(c, "sigstop")),
    ("paused_not_hung_coop", lambda c: sc_paused_not_hung(c, "coop")),
    ("quit", sc_quit),
    ("launch_progress", sc_launch_progress),
    ("network_question", sc_network_question),
    ("restart_game", sc_restart_game),
    ("force_quit_paused", sc_force_quit_paused),
    ("hang", sc_hang),
    ("crash_repeated", sc_crash_repeated),
    ("crash_repeated_restart", sc_crash_repeated_restart),
    ("play_anyway", sc_play_anyway),
    ("malformed", sc_malformed),
    ("launch_deadline", sc_launch_deadline),
    ("oom", sc_oom),
    ("big_loads", sc_big_loads),
    ("gl", sc_gl),
    ("restart_launcher", sc_restart_launcher),
    ("restart_supervisor", sc_restart_supervisor),
    ("reboot_fallback", sc_reboot_fallback),
    ("reboot_fallback_launcher", sc_reboot_fallback_launcher),
    ("pad_slots", sc_pad_slots),
    ("pairing", sc_pairing),
    ("multi_pair", sc_multi_pair),
    ("no_discovery", sc_no_discovery),
    ("pad_lost_pairing", sc_pad_lost_pairing),
    ("pad_silent_pairing", sc_pad_silent_pairing),
    ("launch_cancel", sc_launch_cancel),
    ("pad_test", sc_pad_test),
    ("network_screen", sc_network_screen),
    ("playtime", sc_playtime),
    ("screen_sleep", sc_screen_sleep),
    ("profiles", sc_profiles),
    ("profile_delete", sc_profile_delete),
    ("whos_playing", sc_whos_playing),
]


# ─── perf ─────────────────────────────────────────────────────────────────


def frame_stats(frames, skip_s=2.0):
    if len(frames) < 3:
        return None
    t0 = frames[0][1] + skip_s
    fr = [f for f in frames if f[1] >= t0]
    if len(fr) < 3:
        return None
    dts = [b[1] - a[1] for a, b in zip(fr, fr[1:])]
    span = fr[-1][1] - fr[0][1]
    return {"frames": len(fr), "seconds": round(span, 2), "fps": round((len(fr) - 1) / span, 1),
            "frame_ms_p50": ms(pct(dts, 50)), "frame_ms_p95": ms(pct(dts, 95)),
            "frame_ms_p99": ms(pct(dts, 99)), "frame_ms_max": ms(max(dts)),
            "over_20ms": sum(1 for d in dts if d > 0.020)}


def run_perf(ctx):
    out = {}
    for cart in ctx.args.cart:
        for label, extra in (("vsync", []), ("uncapped", ["--uncapped"])):
            ctx.ensure_idle()
            r, ev = ctx.launch(cart, args=extra + ctx.args.runner_arg)
            if not ev:
                out[f"{cart}/{label}"] = {"error": str(r)}
                continue
            time.sleep(ctx.args.seconds)
            launch = ctx.last_launch()
            m = ctx.sup.mark()
            ctx.sup.call("quit")
            ctx.sup.wait_state("idle", m, 10)
            out[f"{cart}/{label}"] = frame_stats(read_frames(launch["frames"]))
    return out


# ─── audio ────────────────────────────────────────────────────────────────


def analyze_wav(path, pauses):
    with wave.open(path) as w:
        ch, rate, width = w.getnchannels(), w.getframerate(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        return {"error": f"expected 16-bit wav, got {width * 8}-bit"}
    a = array.array("h", raw)
    left = a[0::ch]
    # A 440 Hz sine at amplitude 0.2 changes by at most ~380 counts per sample
    # at 48 kHz. Anything far beyond that is a discontinuity: a pop or click.
    jump = 2000
    silence_amp = 200
    pops, gaps = [], []
    run_start = None
    for i in range(1, len(left)):
        if abs(left[i] - left[i - 1]) > jump:
            pops.append(i / rate)
        quiet = abs(left[i]) < silence_amp
        if quiet and run_start is None:
            run_start = i
        elif not quiet and run_start is not None:
            if (i - run_start) / rate > 0.03:  # a 440 Hz sine crosses zero every 1.1 ms
                gaps.append((round(run_start / rate, 3), round((i - run_start) / rate, 3)))
            run_start = None
    # A click jumps out and back in; count discontinuities within 5 ms as one.
    clicks = [p for i, p in enumerate(pops) if i == 0 or p - pops[i - 1] > 0.005]
    return {"seconds": round(len(left) / rate, 2), "pops": len(clicks),
            "pop_times_s": [round(p, 3) for p in clicks[:20]], "silent_gaps": gaps[:20],
            "expected_gaps": pauses}


def run_audio(ctx):
    if not shutil.which("pw-record"):
        return {"skipped": "pw-record not found"}
    ctx.ensure_idle()
    ctx.sup.call("set_pause_mode", mode=ctx.args.pause_mode)
    wav = os.path.join(ctx.out_dir, f"audio-{ctx.args.pause_mode}.wav")
    rec = subprocess.Popen(["pw-record", "-P", "{ stream.capture.sink=true }", "--rate", "48000",
                            "--channels", "2", "--format", "s16", wav])
    time.sleep(1.0)
    ctx.launch("probe.wasc")
    time.sleep(2.0)
    pauses = 5
    for _ in range(pauses):
        m = ctx.sup.mark()
        ctx.press_home()
        ctx.sup.wait_state("paused", m, 3)
        time.sleep(1.0)
        m = ctx.sup.mark()
        ctx.sup.call("resume")
        ctx.sup.wait_state("running", m, 3)
        time.sleep(1.5)
    m = ctx.sup.mark()
    ctx.sup.call("quit")
    ctx.sup.wait_state("idle", m, 10)
    time.sleep(0.5)
    rec.terminate()
    rec.wait()
    result = analyze_wav(wav, pauses)
    result["wav"] = wav
    result["pause_mode"] = ctx.args.pause_mode
    return result


# ─── main ─────────────────────────────────────────────────────────────────


def write_summary(ctx, kind, data):
    with open(os.path.join(ctx.out_dir, "summary.json"), "w") as f:
        json.dump({"kind": kind, "data": data}, f, indent=2)
    lines = [f"# Bench {kind} ({time.strftime('%Y-%m-%d %H:%M')})", ""]
    if kind == "checks":
        lines += ["| Check | Result | Metrics |", "|---|---|---|"]
        for name, r in data.items():
            res = "skipped" if "skipped" in r else ("PASS" if r.get("passed") else "FAIL")
            detail = r.get("skipped") or r.get("error") or json.dumps(
                r.get("metrics", {k: v for k, v in r.items() if k != "passed"}))
            lines.append(f"| {name} | {res} | {detail} |")
    else:
        lines += ["```json", json.dumps(data, indent=2), "```"]
    with open(os.path.join(ctx.out_dir, "summary.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nwritten to {ctx.out_dir}")


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("command", choices=["checks", "perf", "perf-file", "audio"])
    p.add_argument("files", nargs="*")
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--carts", default=os.path.expanduser("~/couchmix/carts"))
    p.add_argument("--pad", choices=["uinput", "none"], default="none")
    p.add_argument("--only", default="", help="comma-separated check names")
    p.add_argument("--cycles", type=int, default=10)
    p.add_argument("--latency-limit", type=float, default=0.200)
    p.add_argument("--home-limit", type=float, default=0.100, help="Home to menu painted, p95 (s)")
    p.add_argument("--heartbeat-deadline", type=float, default=2.0)
    p.add_argument("--screenshots", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--cart", action="append", default=[], help="perf: cart to measure")
    p.add_argument("--runner-arg", action="append", default=[], help="perf: extra runner arg")
    p.add_argument("--seconds", type=float, default=20)
    p.add_argument("--pause-mode", choices=["sigstop", "coop"], default="sigstop")
    claim.add_args(p)
    args = p.parse_args()

    if args.command == "perf-file":
        for f in args.files:
            print(f, json.dumps(frame_stats(read_frames(f)), indent=2))
        return

    claim.require(args)
    ctx = Ctx(args)
    if args.command == "checks":
        ready = ctx.launcher_ready()
        print("launcher ready:", json.dumps(ready), flush=True)
        only = set(filter(None, args.only.split(",")))
        data = {}
        for name, fn in CHECKS:
            if only and name not in only:
                continue
            print(f"== {name}", flush=True)
            try:
                wake_screen(ctx)  # a dim screen would take the check's first press
                data[name] = fn(ctx)
            except Exception as e:  # noqa: BLE001 -- report and keep going
                data[name] = {"passed": False, "error": f"{type(e).__name__}: {e}"}
            print("   ", json.dumps(data[name]), flush=True)
        write_summary(ctx, "checks", data)
        failed = [n for n, r in data.items() if "skipped" not in r and not r.get("passed")]
        sys.exit(1 if failed else 0)
    elif args.command == "perf":
        write_summary(ctx, "perf", run_perf(ctx))
    elif args.command == "audio":
        write_summary(ctx, "audio", run_audio(ctx))


if __name__ == "__main__":
    main()
