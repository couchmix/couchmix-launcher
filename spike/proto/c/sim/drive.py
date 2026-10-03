#!/usr/bin/env python3
"""Drive slice C in the sim (see run.sh). Keys go in with wtype, Home and
Resume through the supervisor socket, screenshots come from grim.

  drive.py screens --results DIR --out DIR    every screen, as PNGs
  drive.py home --results DIR --out DIR       hidden cost, Home latency, memory
  drive.py pads --results DIR --out DIR       pad presses, from a stand-in for
                                              couchmix-input on its socket

Writes <out>/summary.json and prints it.
"""

import argparse
import glob
import json
import os
import re
import socket
import subprocess
import sys
import time

sys.path.insert(0, "/spike/bench")
from couchmix_bench import Sup, pct, read_jsonl  # noqa: E402

ELECTRON = "/opt/electron/electron"
HZ = os.sysconf("SC_CLK_TCK")


class Drive:
    def __init__(self, args):
        self.args = args
        self.res = args.results
        self.out = args.out
        self.summary = {"mode": args.mode, "screens": []}

    def logs(self, since=0.0):
        return read_jsonl(os.path.join(self.res, "launcher.jsonl"), since)

    def wait_log(self, kind, since, timeout=5.0, **match):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.logs(since):
                if e["kind"] == kind and all(e.get(k) == v for k, v in match.items()):
                    return e
            time.sleep(0.01)
        return None

    def key(self, name, n=1, gap=0.3):
        for _ in range(n):
            subprocess.run(["wtype", "-k", name], check=False)
            time.sleep(gap)

    def type(self, text):
        subprocess.run(["wtype", text], check=False)
        time.sleep(0.4)

    def shot(self, name, wait=0.6):
        time.sleep(wait)
        path = os.path.join(self.out, name + ".png")
        subprocess.run(["grim", path], check=False)
        self.summary["screens"].append(name)
        print("shot", name, flush=True)

    # ── processes ──
    def pids(self):
        r = subprocess.run(["pgrep", "-f", ELECTRON], capture_output=True, text=True)
        return [int(p) for p in r.stdout.split()]

    def ticks(self, pids):
        n = 0
        for p in pids:
            try:
                f = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()
                n += int(f[11]) + int(f[12])  # utime, stime
            except OSError:
                pass
        return n

    def memory(self):
        rss = pss = anon = 0
        procs = []
        for p in self.pids():
            try:
                roll = open(f"/proc/{p}/smaps_rollup").read()
                cmd = open(f"/proc/{p}/cmdline").read()
            except OSError:
                continue
            kb = {m.group(1): int(m.group(2)) for m in re.finditer(r"^(\w+):\s+(\d+) kB", roll, re.M)}
            rss += kb.get("Rss", 0)
            pss += kb.get("Pss", 0)
            anon += kb.get("Anonymous", 0)
            m = re.search(r"--type=([\w-]+)", cmd)
            kind = m.group(1) if m else "browser"
            if kind == "utility":
                m = re.search(r"--utility-sub-type=([\w.]+)", cmd)
                kind = m.group(1).rsplit(".", 1)[-1] if m else kind
            procs.append({"pid": p, "type": kind, "rss_mb": round(kb.get("Rss", 0) / 1024, 1),
                          "pss_mb": round(kb.get("Pss", 0) / 1024, 1)})
        return {"processes": len(procs), "rss_mb": round(rss / 1024, 1), "pss_mb": round(pss / 1024, 1),
                "anon_mb": round(anon / 1024, 1), "by_process": procs}

    def switches(self, pids):
        """Context switches of every thread: about the number of wakeups."""
        n = 0
        for p in pids:
            for st in glob.glob(f"/proc/{p}/task/*/status"):
                try:
                    txt = open(st).read()
                except OSError:
                    continue
                n += sum(int(x) for x in re.findall(r"ctxt_switches:\s+(\d+)", txt))
        return n

    def cpu(self, seconds):
        """Share of one core all Electron processes used over seconds, and
        their threads' context switches a second."""
        pids = self.pids()
        a, wa = self.ticks(pids), self.switches(pids)
        time.sleep(seconds)
        b, wb = self.ticks(pids), self.switches(pids)
        return {"ticks": b - a, "seconds": seconds, "pct_of_core": round(100 * (b - a) / HZ / seconds, 2),
                "switches_per_s": round((wb - wa) / seconds, 1)}

    def wl_size(self):
        try:
            return os.path.getsize(os.path.join(self.res, "electron.wl"))
        except OSError:
            return 0

    def wl_requests(self, start, end):
        """Surface commits and buffer attaches the launcher sent between two
        offsets of its WAYLAND_DEBUG log."""
        with open(os.path.join(self.res, "electron.wl"), "rb") as f:
            f.seek(start)
            chunk = f.read(end - start).decode("utf-8", "replace")
        # libwayland writes "wl_surface#12", older versions "wl_surface@12".
        return {"commits": len(re.findall(r"-> wl_surface[#@]\d+\.commit\(", chunk)),
                "attaches": len(re.findall(r"-> wl_surface[#@]\d+\.attach\(", chunk)),
                "frame_requests": len(re.findall(r"-> wl_surface[#@]\d+\.frame\(", chunk)),
                "presented": len(re.findall(r"\.presented\(", chunk))}

    def toplevels(self):
        r = subprocess.run(["wlrctl", "toplevel", "list"], capture_output=True, text=True)
        return r.stdout.strip().splitlines()

    def active(self, app_id):
        r = subprocess.run(["wlrctl", "toplevel", "find", f"app_id:{app_id}", "state:active"],
                           capture_output=True)
        return r.returncode == 0

    def frames_since(self, since):
        return [e for e in self.logs(since) if e["kind"] == "frames"]

    def start(self):
        e = self.wait_log("first_paint", 0, timeout=30)
        if not e:
            raise SystemExit("no first_paint from the launcher")
        start = next((x for x in self.logs() if x["kind"] == "launcher_start"), None)
        self.summary["start_to_first_paint_s"] = round(e["t"] - start["t"], 3) if start else None
        time.sleep(0.5)
        self.summary["toplevels"] = self.toplevels()
        subprocess.run(["wlrctl", "toplevel", "focus", "app_id:couchmix-launcher"], check=False)
        time.sleep(1.5)  # covers decoded, attract running
        gpu = self.wait_log("gpu", 0, timeout=5)
        self.summary["gpu"] = gpu and {k: v for k, v in gpu.items() if k not in ("t", "kind")}

    # ── screens, against the fake supervisor ──
    def screens(self):
        sock = os.path.join(os.environ["XDG_RUNTIME_DIR"], "couchmix.sock")
        sup = Sup(sock)
        self.start()
        self.shot("01-library")
        self.key("Right")
        self.shot("02-library-focus-moved", 0.4)
        self.key("Down", 2)
        self.shot("03-library-scrolled", 0.4)
        self.key("Up", 2)
        self.key("Left")
        self.key("Right", 2)  # Lantern Keep: not installed, with a save
        self.key("Return")
        self.shot("04-game-page", 0.8)
        self.key("Right")
        self.key("Down", 2)
        self.shot("05-game-page-text-scrolled", 0.5)
        self.key("Escape")
        self.key("Escape")
        self.key("Left", 2)  # Probe: installed
        self.key("Return")
        self.shot("06-game-page-installed", 0.8)
        self.key("Escape")
        self.key("Up")
        self.shot("07-library-add-focused", 0.4)
        self.key("Return")
        self.shot("08-keyboard", 0.6)
        self.key("Down", 2)
        self.key("Right", 3)
        self.key("Return")
        self.type("github.com/example/neon/releases/download/v2.0.0/neon-drift.wasc")
        self.shot("09-keyboard-typed", 0.5)
        self.key("Escape")
        self.key("Down")
        # A toast: the fake broadcasts a finished download.
        games = sup.call("library").get("games") or []
        probe = next(g for g in games if g.get("name") == "Probe")
        sup.call("fake", op="event", event={"event": "download", "id": probe["id"], "state": "installed",
                                             "got": 1, "total": 1})
        self.shot("10-toast", 0.45)
        time.sleep(4.5)
        # Home over a "game" (the fake has no window: the dim is over black).
        m = sup.mark()
        sup.call("launch", game=probe["id"])
        sup.wait_state("running", m, 10)
        time.sleep(0.5)
        self.summary["hidden_toplevels"] = self.toplevels()
        t = time.monotonic()
        sup.call("home", t=t)
        p = self.wait_log("painted", t, state="paused")
        self.summary["fake_home_to_painted_ms"] = round((p["t"] - t) * 1000, 1) if p else None
        self.shot("11-home-menu", 0.4)
        self.key("Down")
        self.shot("12-home-menu-focus-moved", 0.4)
        self.key("Up")
        m = sup.mark()
        sup.call("resume")
        sup.wait_state("running", m, 5)
        time.sleep(0.5)
        self.shot("13-game-in-front-launcher-hidden", 0.2)
        m = sup.mark()
        sup.call("quit")
        sup.wait_state("idle", m, 5)
        self.shot("14-library-after-game", 0.8)
        self.summary["frames"] = self.frames_since(0)

    # ── hidden cost and Home latency, against the real supervisor ──
    def home(self):
        sock = os.path.join(os.environ["XDG_RUNTIME_DIR"], "couchmix.sock")
        sup = Sup(sock)
        self.start()
        s = self.summary
        time.sleep(3)
        s["memory_library"] = self.memory()
        off0 = self.wl_size()
        s["cpu_library_attract"] = self.cpu(10)
        s["cpu_library_attract"]["wayland"] = self.wl_requests(off0, self.wl_size())
        self.key("Return")  # a dev cart's page: nothing moves
        time.sleep(1.5)
        s["cpu_static_game_page"] = self.cpu(10)
        self.shot("20-static-game-page", 0)
        self.key("Escape")
        time.sleep(1)

        m = sup.mark()
        r = sup.call("launch", cart="probe.wasc")
        if not sup.wait_state("running", m, 30):
            raise SystemExit(f"probe didn't start: {r}")
        time.sleep(1.5)
        s["toplevels_with_game"] = self.toplevels()
        # Hidden behind the game: nothing drawn, nothing committed.
        t0, off0 = time.monotonic(), self.wl_size()
        s["cpu_hidden"] = self.cpu(10)
        t1, off1 = time.monotonic(), self.wl_size()
        s["hidden_window"] = {
            "seconds": round(t1 - t0, 2),
            "wayland": self.wl_requests(off0, off1),
            "launcher_records": sorted({e["kind"] for e in self.logs(t0) if e["t"] < t1}),
            "painted_or_frames": len([e for e in self.logs(t0) if e["t"] < t1
                                      and e["kind"] in ("painted", "frames", "visible_painted")]),
        }
        s["memory_hidden"] = self.memory()

        cycles = []
        for i in range(self.args.cycles):
            m = sup.mark()
            t = time.monotonic()
            sup.call("home", t=t)
            if not sup.wait_state("paused", m, 3):
                raise SystemExit(f"cycle {i}: never paused")
            p = self.wait_log("painted", t, state="paused")
            shown = self.wait_log("window_shown", t, timeout=1)
            vis = self.wait_log("visible_painted", t, timeout=1)
            done = [e for e in read_jsonl(os.path.join(self.res, "events.jsonl"), t) if e["kind"] == "home_done"]
            focus = [e for e in read_jsonl(os.path.join(self.res, "events.jsonl"), t) if e["kind"] == "focus"]
            cycles.append({
                "painted_ms": round((p["t"] - t) * 1000, 1) if p else None,
                "window_shown_ms": round((shown["t"] - t) * 1000, 1) if shown else None,
                "visible_painted_ms": round((vis["t"] - t) * 1000, 1) if vis else None,
                "supervisor_home_done_ms": round((done[-1]["t"] - t) * 1000, 1) if done else None,
                "wlrctl_focus_ok": focus[-1].get("ok") if focus else None,
                "launcher_active": self.active("couchmix-launcher"),
            })
            if i == 0:
                self.shot("21-home-over-game", 0.35)
            time.sleep(0.6)
            m = sup.mark()
            sup.call("resume", t=time.monotonic())
            sup.wait_state("running", m, 3)
            time.sleep(0.6)
            cycles[-1]["game_active_after_resume"] = self.active("couchmix-game")
        painted = [c["painted_ms"] for c in cycles if c["painted_ms"] is not None]
        s["home_cycles"] = cycles
        s["home_to_painted_ms"] = {"n": len(painted), "p50": pct(painted, 50), "p95": pct(painted, 95),
                                   "max": max(painted) if painted else None}

        m = sup.mark()
        t = time.monotonic()
        sup.call("home", t=t)
        sup.wait_state("paused", m, 3)
        time.sleep(0.5)
        m = sup.mark()
        t = time.monotonic()
        sup.call("quit")
        sup.wait_state("idle", m, 10)
        p = self.wait_log("painted", t, state="idle")
        s["quit_to_library_painted_ms"] = round((p["t"] - t) * 1000, 1) if p else None
        self.shot("22-library-after-quit", 0.8)

        # A crash: its toast waits for the library.
        m = sup.mark()
        sup.call("launch", cart="crash.wasc")
        sup.wait_state("idle", m, 20)
        self.shot("23-toast-after-crash", 0.5)
        time.sleep(1)
        s["memory_end"] = self.memory()
        s["frames"] = self.frames_since(0)
        sys.path.insert(0, "/spike/proto/c/tools")
        import presented
        s["presentation"] = presented.analyse(os.path.join(self.res, "electron.wl"), self.res)
        self.restarts(sup)

    def relaunch(self, name):
        env = dict(os.environ, WAYLAND_DEBUG="client")
        err = open(os.path.join(self.res, name + ".wl"), "w")
        subprocess.Popen([ELECTRON, "--no-sandbox", "--ozone-platform=wayland", "/spike/proto/c/app",
                          "--results", self.res], stdout=err, stderr=err, env=env)

    def kill(self):
        t = time.monotonic()
        subprocess.run(["pkill", "-9", "-f", ELECTRON], check=False)
        while self.pids():
            time.sleep(0.01)
        return t

    def restarts(self, sup):
        """kill -9 to the first frame; and a restart under a running game,
        which mustn't show the window until Home."""
        s = self.summary
        t = self.kill()
        self.relaunch("restart-idle")
        first = self.wait_log("first_paint", t, timeout=15)
        start = self.wait_log("launcher_start", t, timeout=1)
        s["kill_to_first_paint_s"] = round(first["t"] - t, 3) if first else None
        s["exec_to_first_paint_s"] = (round(first["t"] - start["t"] + start["since_exec_s"], 3)
                                      if first and start and start.get("since_exec_s") is not None else None)
        time.sleep(2)
        m = sup.mark()
        sup.call("launch", cart="probe.wasc")
        sup.wait_state("running", m, 30)
        time.sleep(1)
        t = self.kill()
        self.relaunch("restart-under-game")
        started = self.wait_log("launcher_start", t, timeout=10)
        time.sleep(3)
        shown = [e for e in self.logs(t) if e["kind"] in ("window_shown", "first_paint")]
        with open(os.path.join(self.res, "restart-under-game.wl"), errors="replace") as f:
            wl = f.read()
        s["restart_under_game"] = {
            "launcher_started": bool(started),
            "shown_while_game_runs": len(shown),
            "toplevels": self.toplevels(),
            "wayland_before_home": {
                "xdg_toplevels": len(re.findall(r"-> xdg_surface[#@]\d+\.get_toplevel\(", wl)),
                "attaches": len(re.findall(r"-> wl_surface[#@]\d+\.attach\(", wl)),
                "commits": len(re.findall(r"-> wl_surface[#@]\d+\.commit\(", wl)),
            },
        }
        self.shot("24-restart-under-game-before-home", 0)
        t = time.monotonic()
        m = sup.mark()
        sup.call("home", t=t)
        sup.wait_state("paused", m, 3)
        p = self.wait_log("painted", t, state="paused")
        s["restart_under_game"]["home_painted_ms"] = round((p["t"] - t) * 1000, 1) if p else None
        self.shot("25-home-after-restart-under-game", 0.4)
        m = sup.mark()
        sup.call("quit")
        sup.wait_state("idle", m, 10)


class FakeInput:
    """couchmix-input's socket, speaking its protocol, so pad presses can be
    sent without a pad (no /dev in the sim)."""

    def __init__(self, path):
        if os.path.exists(path):
            os.unlink(path)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(1)
        self.srv.settimeout(30)
        self.conn, _ = self.srv.accept()

    def send(self, **msg):
        msg.setdefault("t", time.monotonic())
        self.conn.sendall((json.dumps(msg) + "\n").encode())

    def pads(self, n):
        self.send(event="pads", pads=[{"key": f"fake/pad{i}", "slot": i, "name": "Test Pad",
                                       "battery": None, "has_home": True, "silent": False}
                                      for i in range(n)])

    def press(self, action, gap=0.3):
        self.send(event="press", action=action, slot=0, key="fake/pad0", repeat=False, via="button")
        self.send(event="release", action=action, slot=0, key="fake/pad0")
        time.sleep(gap)


def pads_mode(d):
    sock = os.path.join(os.environ["XDG_RUNTIME_DIR"], "couchmix.sock")
    sup = Sup(sock)
    pad = FakeInput(os.path.join(os.environ["XDG_RUNTIME_DIR"], "couchmix-input.sock"))
    pad.pads(0)
    d.start()
    t0 = time.monotonic()
    pad.pads(1)
    d.shot("30-pad-joined-toast", 0.5)
    for a in ("right", "right", "down", "left", "up"):
        pad.press(a)
    pad.press("confirm")
    d.shot("31-pad-game-page", 0.6)
    pad.press("right")
    pad.press("down")
    pad.press("back")
    pad.press("back")
    pad.press("y")
    d.shot("32-pad-y-toast", 0.5)
    games = sup.call("library").get("games") or []
    probe = next(g for g in games if g.get("name") == "Probe")
    m = sup.mark()
    sup.call("launch", game=probe["id"])
    sup.wait_state("running", m, 10)
    time.sleep(0.3)
    pad.press("right")  # couchmix-input sends nothing but Home while a game runs; this must do nothing
    t = time.monotonic()
    sup.call("home", t=t)  # what couchmix-input does for a Home press
    pad.send(event="press", action="home", slot=0, key="fake/pad0", repeat=False, via="button", sent="home")
    time.sleep(0.4)
    pad.press("down")
    pad.press("confirm")  # Quit to library
    sup.wait_state("idle", m, 5)
    d.shot("33-pad-after-quit", 0.6)
    moves = [e for e in d.logs(t0) if e["kind"] == "focus_moved"]
    d.summary["pad_focus_moves"] = [(e["screen"], e["from"], e["to"]) for e in moves]
    d.summary["pad_toasts"] = [e["text"] for e in d.logs(t0) if e["kind"] == "toast"]
    d.summary["pad_records"] = sorted({e["kind"] for e in d.logs(t0)})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["screens", "home", "pads"])
    p.add_argument("--results", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--cycles", type=int, default=10)
    args = p.parse_args()
    d = Drive(args)
    try:
        pads_mode(d) if args.mode == "pads" else getattr(d, args.mode)()
    finally:
        with open(os.path.join(args.out, "summary.json"), "w") as f:
            json.dump(d.summary, f, indent=2)
        print(json.dumps({k: v for k, v in d.summary.items() if k != "frames"}, indent=2))


if __name__ == "__main__":
    main()
