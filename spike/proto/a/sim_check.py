#!/usr/bin/env python3
"""Drive slice A through the supervisor socket and check it, in the sim.

  sim_check.py send CMD [JSON]     one supervisor command, print the reply
  sim_check.py home [--cycles N]   launch a dev cart, then N rounds of Home
                                   and Resume through the socket, as the
                                   bench does without a pad; then quit
  sim_check.py cpu [--seconds S]   the launcher's CPU and context switches
                                   (all threads, and the main one) over S s
  sim_check.py memory              its RSS and PSS

home reports, as JSON: Home to the paused menu painted (from the
launcher's "painted" record) and to the supervisor's home_done, Resume to
the game's next frame, the launcher's "hidden" records (presents while a
game was in front must be 0, and how often its loop woke), the Wayland
commits it made while hidden if --wayland-log is the launcher's
WAYLAND_DEBUG output, and its RSS and PSS.
"""

import argparse
import json
import os
import socket
import sys
import time


class Sup:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)
        self.f = self.s.makefile("rb")

    def call(self, cmd, **kw):
        self.s.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        while True:
            msg = json.loads(self.f.readline())
            if msg.get("reply_to") == cmd:
                return msg


def read_jsonl(path, since=0.0):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("t", 0) >= since:
                    out.append(e)
    except OSError:
        pass
    return out


def wait_for(path, kind, since, timeout=5.0, **match):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        for e in read_jsonl(path, since):
            if e.get("kind") == kind and all(e.get(k) == v for k, v in match.items()):
                return e
        time.sleep(0.005)
    return None


def frames_after(path, t):
    try:
        with open(path) as f:
            for line in f:
                p = line.split()
                if len(p) == 3 and p[0] == "F":
                    p = p[1:]
                if len(p) == 2 and p[0].isdigit() and int(p[1]) / 1e6 > t:
                    return int(p[1]) / 1e6
    except OSError:
        pass
    return None


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] * 1000, 1)


def memory(pid):
    out = {}
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith(("VmRSS", "RssAnon", "RssFile", "Threads")):
                    k, v = line.split(":", 1)
                    out[k] = v.strip()
        with open(f"/proc/{pid}/smaps_rollup") as f:
            for line in f:
                if line.startswith("Pss:"):
                    out["Pss"] = line.split(":", 1)[1].strip()
    except OSError as e:
        out["error"] = str(e)
    return out


def cpu(pid, seconds):
    """CPU use and context switches per second, from /proc."""
    tick = os.sysconf("SC_CLK_TCK")

    def sample():
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        ticks = int(fields[11]) + int(fields[12])  # utime + stime
        ctx, main = 0, 0
        for tid in os.listdir(f"/proc/{pid}/task"):
            try:
                with open(f"/proc/{pid}/task/{tid}/status") as f:
                    n = sum(int(line.split()[1]) for line in f if "ctxt_switches" in line)
            except OSError:
                continue
            ctx += n
            if tid == str(pid):
                main = n
        return time.monotonic(), ticks, ctx, main
    t0, c0, x0, m0 = sample()
    time.sleep(seconds)
    t1, c1, x1, m1 = sample()
    dt = t1 - t0
    return {"seconds": round(dt, 1), "cpu_pct": round(100 * (c1 - c0) / tick / dt, 2),
            "ctx_switches_per_s": round((x1 - x0) / dt, 1), "main_thread_per_s": round((m1 - m0) / dt, 1)}


def launcher_pid(results):
    return next((e["pid"] for e in reversed(read_jsonl(os.path.join(results, "launcher.jsonl")))
                 if e.get("kind") == "launcher_start"), None)


def commits(path, start, end):
    """wl_surface commits the launcher sent between two byte offsets of its
    WAYLAND_DEBUG log."""
    with open(path, "rb") as f:
        f.seek(start)
        chunk = f.read(end - start).decode("utf-8", "replace")
    return sum(1 for line in chunk.splitlines() if "-> wl_surface@" in line and ".commit(" in line)


def home(args):
    launcher = os.path.join(args.results, "launcher.jsonl")
    events = os.path.join(args.results, "events.jsonl")
    sup = Sup(args.socket)
    if sup.call("status").get("state") != "idle":
        sup.call("force_quit")
        time.sleep(1)
    t = time.monotonic()
    r = sup.call("launch", cart=args.cart)
    if not r.get("ok"):
        return {"error": f"launch refused: {r}"}
    ev = wait_for(events, "state", t, 20, state="running")
    if not ev:
        return {"error": "the game never ran"}
    frames_path = [e for e in read_jsonl(events, t) if e.get("kind") == "launch"][-1].get("frames")
    time.sleep(1.0)
    painted, home_done, resumed, hidden_commits = [], [], [], []
    wl = args.wayland_log
    for i in range(args.cycles):
        # Hidden: from a moment after the game is in front to just before Home.
        if wl:
            mark0 = os.path.getsize(wl)
        time.sleep(args.hidden_s)
        if wl:
            hidden_commits.append(commits(wl, mark0, os.path.getsize(wl)))
        t_home = time.monotonic()
        sup.call("home", t=t_home)
        p = wait_for(launcher, "painted", t_home, 3, state="paused")
        d = [e for e in read_jsonl(events, t_home) if e.get("kind") == "home_done"]
        if p:
            painted.append(p["t"] - t_home)
        if d:
            home_done.append(d[-1]["t"] - t_home)
        if i == 0 and args.shot:
            time.sleep(0.4)
            os.system(f"grim {args.shot}")
        time.sleep(0.5)
        t_res = time.monotonic()
        sup.call("resume", t=t_res)
        f = None
        end = time.monotonic() + 2
        while f is None and time.monotonic() < end:
            f = frames_after(frames_path, t_res)
            time.sleep(0.005)
        if f:
            resumed.append(f - t_res)
        time.sleep(0.3)
    sup.call("quit")
    wait_for(events, "state", t, 10, state="idle")
    hidden = [e for e in read_jsonl(launcher, t) if e.get("kind") == "hidden"]
    pid = launcher_pid(args.results)
    out = {
        "cycles": args.cycles,
        "home_to_menu_painted_ms": {"p50": pct(painted, 50), "p95": pct(painted, 95), "max": pct(painted, 100),
                                    "n": len(painted)},
        "home_to_supervisor_done_ms_p50": pct(home_done, 50),
        "resume_to_game_frame_ms": {"p50": pct(resumed, 50), "p95": pct(resumed, 95), "n": len(resumed)},
        "hidden": [{k: e.get(k) for k in ("s", "wakeups", "presents")} for e in hidden],
        "presents_while_hidden": sum(e.get("presents", 0) for e in hidden),
        "launcher_memory": memory(pid) if pid else None,
    }
    if wl:
        out["wayland_commits_while_hidden"] = hidden_commits
    return out


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser()
    p.add_argument("what", choices=["send", "home", "memory", "cpu"])
    p.add_argument("rest", nargs="*")
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--results", default="/tmp/couchmix-results")
    p.add_argument("--cart", default="probe.wasc")
    p.add_argument("--cycles", type=int, default=10)
    p.add_argument("--hidden-s", type=float, default=1.0)
    p.add_argument("--wayland-log")
    p.add_argument("--shot", help="grim the first Home menu to this path")
    p.add_argument("--seconds", type=float, default=5.0)
    p.add_argument("--label", default="")
    a = p.parse_args()
    if a.what == "send":
        kw = json.loads(a.rest[1]) if len(a.rest) > 1 else {}
        print(json.dumps(Sup(a.socket).call(a.rest[0], **kw)))
    elif a.what == "memory":
        pid = launcher_pid(a.results)
        print(json.dumps(memory(pid) if pid else {"error": "no launcher_start"}))
    elif a.what == "cpu":
        pid = launcher_pid(a.results)
        print(json.dumps({"label": a.label, **cpu(pid, a.seconds)} if pid else {"error": "no launcher_start"}))
    else:
        print(json.dumps(home(a), indent=1))


if __name__ == "__main__":
    sys.exit(main())
