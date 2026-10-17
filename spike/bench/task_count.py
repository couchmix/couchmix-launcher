#!/usr/bin/env python3
"""How many tasks a game's scope holds (milestone 011, item 3).

  task_count.py measure [--only name,name] [--dev x.cmx] [--play 15] [--pads 1] [--replug] [--port 8720]
  task_count.py limit --tasks-max N [--cart probe.cmx]

measure plays each cart bench/carts.json expects to play, from the
library, through the live console, as a player would: launch, play with a
uinput pad pressing buttons, Home and Resume, Restart from the Home menu,
play again, and Quit. The list's files are served on 127.0.0.1:--port and
added by that URL, as the sweep does (cart_sweep.add_cart): on the sweep's
port the games are the sweep's, and a new build of a file is installed
again. --dev x.cmx plays a dev cart from --carts instead. Every --every
seconds (5 ms) it reads the game's thread count (/proc Threads, summed
over the processes in its scope: bwrap, its reaper and the game; milestone
021), and the scope's pids.current, pids.peak and cgroup.procs, and keeps
the maximum of each per phase, with the threads' names at the run's
highest count. --pads plugs in more uinput pads for the
whole run, and --replug unplugs and plugs back the first one while the game
plays. Writes <results>/tasks-<time>/summary.{json,md}.

limit starts a second supervisor as a transient user unit, with its own
socket, runtime directory, results and library under
<results>/tasks-limit-<time>/, and --tasks-max N; launches one dev cart
through it; and reports how the game ended (the reason, its detail and the
scope's pids.events) and how long that took. The console must be idle: the
test supervisor reaps couchmix-game scopes at start, as any supervisor
does.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from cart_sweep import PORT, CartServer, add_cart, cart_file, sha256  # noqa: E402
from couchmix_bench import Log, Pad, Sup  # noqa: E402

PRESSES = ["start", "a", "right", "down", "left", "up", "x", "y", "b", "lstick_left", "lstick_right"]
PHASES = ["launch", "play", "paused", "resumed", "restart", "replay", "quit"]


def now():
    return time.monotonic()


def read_int(path):
    try:
        with open(path) as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def threads_of(pid):
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def names_of(pid):
    """The threads' names, counted, with trailing numbers made '#'."""
    out = Counter()
    try:
        tids = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return {}
    for tid in tids:
        try:
            with open(f"/proc/{pid}/task/{tid}/comm") as f:
                out[re.sub(r"\d+$", "#", f.read().strip())] += 1
        except OSError:
            pass
    return dict(out.most_common())


def scope_of(pid):
    """The game's scope cgroup, once systemd-run has moved into it."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            for line in f:
                if line.startswith("0::"):
                    path = "/sys/fs/cgroup" + line[3:].strip()
                    if os.path.basename(path).startswith("couchmix-game-"):
                        return path
    except OSError:
        pass
    return None


class Sampler(threading.Thread):
    """Samples the game's tasks every `every` seconds into per-phase maxima."""

    def __init__(self, every):
        super().__init__(daemon=True)
        self.every = every
        self.lock = threading.Lock()
        self.pid = None
        self.cg = None
        self.phase = None
        self.stats = {}
        self.top = 0
        self.top_names = {}
        self.top_phase = None
        self.peak = None  # the scope's pids.peak, last read
        self.procs = set()  # every pid seen in the scope
        self.stop = False

    def follow(self, pid, phase):
        with self.lock:
            if pid != self.pid:
                self.pid, self.cg = pid, None
            self.phase = phase

    def run(self):
        while not self.stop:
            self.sample()
            time.sleep(self.every)

    def sample(self):
        with self.lock:
            pid, phase = self.pid, self.phase
        if not pid or not phase:
            return
        th = threads_of(pid)
        if self.cg is None:
            self.cg = scope_of(pid)
        cur = peak = None
        procs = []
        if self.cg:
            cur = read_int(os.path.join(self.cg, "pids.current"))
            peak = read_int(os.path.join(self.cg, "pids.peak"))
            try:
                with open(os.path.join(self.cg, "cgroup.procs")) as f:
                    procs = [int(x) for x in f.read().split()]
            except (OSError, ValueError):
                procs = []
        if procs:  # the jail's processes, the game's among them
            th = sum(threads_of(p) or 0 for p in procs)
        if th is None and cur is None:
            return
        s = self.stats.setdefault(phase, {"samples": 0, "threads": 0, "pids_current": 0, "pids_peak": 0,
                                          "procs": 0})
        s["samples"] += 1
        s["threads"] = max(s["threads"], th or 0)
        s["pids_current"] = max(s["pids_current"], cur or 0)
        s["pids_peak"] = max(s["pids_peak"], peak or 0)
        s["procs"] = max(s["procs"], len(procs))
        self.procs.update(procs)
        if peak:
            self.peak = max(self.peak or 0, peak)
        if th and th > self.top:
            self.top, self.top_phase = th, phase
            self.top_names = names_of(pid)


class Run:
    def __init__(self, args):
        self.args = args
        self.sup = Sup(args.socket)
        self.events = Log(os.path.join(args.results, "events.jsonl"))
        self.pads = []
        self.server = None  # the list's carts, for the library to take

    def call(self, cmd, **kw):
        return self.sup.call(cmd, timeout=15, **kw)

    def ensure_idle(self):
        if self.call("status").get("state") == "idle":
            return
        m = self.sup.mark()
        self.call("quit")
        if not self.sup.wait_state("idle", m, 10):
            m = self.sup.mark()
            self.call("force_quit")
            self.sup.wait_state("idle", m, 10)

    def game_id(self, cart):
        """(the cart's game id, None) once the library has its file
        installed, or (None, why not). The library's list has no URLs, so
        a game is found by adding its URL again (add_cart)."""
        path = cart_file(cart, self.args.list)
        if not os.path.isfile(path):
            return None, f"{path} isn't there" + (": build it with bench/ports/build.py"
                                                  if cart.get("kind") == "port" else "")
        r, rec, _ = add_cart(self.sup, self.server.url(cart["name"]), sha256(path))
        if not r.get("ok"):
            return None, f"add refused: {r.get('reason') or r.get('error')}"
        if rec["state"] != "installed":
            why = rec.get("unplayable") or rec.get("error") or {}
            return None, f"{rec['state']}: {why.get('reason') or why.get('kind')}: {why.get('detail')}"
        return r["id"], None

    def press_for(self, seconds, sampler):
        end = now() + seconds
        i = 0
        while now() < end:
            if self.pads:
                self.pads[0].tap(PRESSES[i % len(PRESSES)], hold=0.1)
            i += 1
            time.sleep(0.2)

    def home(self):
        m = self.sup.mark()
        if self.pads:
            self.pads[0].tap("home")
        else:
            self.call("home", t=now())
        return self.sup.wait_state("paused", m, 5)

    def resume(self):
        m = self.sup.mark()
        if self.pads:
            self.pads[0].tap("a")  # Resume is the menu's first item
        else:
            self.call("resume", t=now())
        return self.sup.wait_state("running", m, 5)

    def measure(self, cart):
        a = self.args
        res = {"name": cart["name"]}
        self.ensure_idle()
        if cart.get("dev"):
            launch = {"cart": cart["dev"]}
        else:
            gid, why = self.game_id(cart)
            if not gid:
                res["error"] = f"not installed: {why}"
                return res
            launch = {"game": gid}
        self.call("reset_failures", **launch)
        smp = Sampler(a.every)
        smp.start()
        problems = []
        try:
            t0 = now()
            m = self.sup.mark()
            r = self.call("launch", **launch)
            if not r.get("ok"):
                res["error"] = f"launch: {r}"
                return res
            smp.follow(r["pid"], "launch")
            if not self.sup.wait_state("running", m, a.launch_timeout):
                problems.append("no first frame")
                return res
            res["first_frame_s"] = round(now() - t0, 2)
            time.sleep(2.0)
            smp.follow(r["pid"], "play")
            replug_at = a.play / 2 if a.replug and self.pads else None
            if replug_at:
                self.press_for(replug_at, smp)
                self.pads[0].close()
                time.sleep(1.0)
                self.pads[0] = Pad(phys="couchmix-tasks/pad0")
                self.press_for(a.play - replug_at, smp)
            else:
                self.press_for(a.play, smp)
            smp.follow(r["pid"], "paused")
            if not self.home():
                problems.append("never paused")
            time.sleep(1.5)
            smp.follow(r["pid"], "resumed")
            if not self.resume():
                problems.append("never resumed")
            self.press_for(3.0, smp)
            if not self.home():
                problems.append("never paused before Restart")
            smp.follow(r["pid"], "restart")
            m = self.sup.mark()
            self.call("restart")
            # The old runner exits; the new one is a new pid in a new scope.
            if not self.sup.wait(lambda e: e.get("event") == "terminated", m, 10):
                problems.append("Restart: the game didn't end")
            new = None
            deadline = now() + a.launch_timeout
            while now() < deadline and not new:
                st = self.call("status")
                if st.get("pid") and st["pid"] != r["pid"]:
                    new = st["pid"]
                time.sleep(0.005)
            if not new:
                problems.append("Restart: no new runner")
                return res
            smp.follow(new, "restart")
            if not self.sup.wait_state("running", m, a.launch_timeout):
                problems.append("Restart: no first frame")
            time.sleep(2.0)
            smp.follow(new, "replay")
            self.press_for(5.0, smp)
            smp.follow(new, "quit")
            m = self.sup.mark()
            self.call("quit")
            term = self.sup.wait(lambda e: e.get("event") == "terminated", m, 10)
            self.sup.wait_state("idle", m, 10)
            res["ended"] = term and term.get("reason")
            if res["ended"] != "quit":
                problems.append(f"ended as {res['ended']}")
            # The supervisor's own reading (its log has more than its event),
            # once its writer has caught up with the event.
            try:
                self.call("sync_log")
            except (OSError, TimeoutError):
                pass
            logged = [e for e in self.events.read() if e.get("kind") == "terminated"]
            if logged and logged[-1].get("tasks_peak") is not None:
                res["supervisor_tasks_peak"] = logged[-1]["tasks_peak"]
        finally:
            smp.stop = True
            smp.join(1.0)
            res["phases"] = smp.stats
            res["threads_max"] = smp.top
            res["threads_max_in"] = smp.top_phase
            res["names_at_max"] = smp.top_names
            res["pids_peak"] = smp.peak
            # Processes in one scope at once (systemd-run execs the runner, so
            # 1); the restart's runner is another scope.
            res["scope_procs"] = max((v["procs"] for v in smp.stats.values()), default=None)
            res["runner_pids"] = len(smp.procs)
            res["problems"] = problems
            self.ensure_idle()
        return res


def table(results):
    lines = ["| Cart | Launch | Play | Paused | Resumed | Restart | Replay | Quit | Threads max | pids.peak | "
             "Supervisor's | Procs | |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        ph = r.get("phases") or {}
        cells = [str((ph.get(p) or {}).get("threads", "")) for p in PHASES]
        lines.append(f"| {r['name']} | " + " | ".join(cells) +
                     f" | {r.get('threads_max', '')} | {r.get('pids_peak', '')} | "
                     f"{r.get('supervisor_tasks_peak', '')} | {r.get('scope_procs', '')} | "
                     f"{'; '.join(r.get('problems') or []) or r.get('error', '')} |")
    return lines


def cmd_measure(args):
    with open(args.list) as f:
        carts = [c for c in json.load(f)["carts"] if c["expect"] == "plays"]
    only = set(filter(None, args.only.split(",")))
    carts = [c for c in carts if not only or c["name"] in only]
    if args.dev:
        carts = [c for c in carts if only] + [{"name": d, "dev": d} for d in args.dev]
    out = os.path.join(args.results, "tasks-" + time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    run = Run(args)
    listed = [c for c in carts if not c.get("dev")]
    if listed:
        run.server = CartServer({f"/{c['name']}.cmx": cart_file(c, args.list) for c in listed}, args.port)
    for i in range(args.pads):
        run.pads.append(Pad(phys=f"couchmix-tasks/pad{i}"))
    results = []
    for cart in carts:
        print(f"== {cart['name']}", flush=True)
        try:
            res = run.measure(cart)
        except Exception as e:  # noqa: BLE001 -- report and go on
            res = {"name": cart["name"], "error": f"{type(e).__name__}: {e}"}
            try:
                run.ensure_idle()
            except Exception:  # noqa: BLE001
                pass
        results.append(res)
        print("   ", json.dumps(res), flush=True)
    for p in run.pads:
        p.close()
    if run.server:
        run.server.close()
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump({"pads": args.pads, "replug": args.replug, "play": args.play, "every": args.every,
                   "carts": results}, f, indent=2)
    lines = [f"# Task count ({time.strftime('%Y-%m-%d %H:%M')}, {args.pads} pad(s)"
             f"{', replug' if args.replug else ''})", "",
             "Most threads the game had in each phase (/proc Threads, its whole jail); the scope's pids.peak over the "
             "whole run, and the supervisor's tasks_peak for the last run; and the most processes the scope "
             "held at once.", ""] + table(results)
    with open(os.path.join(out, "summary.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"\nwritten to {out}")


def cmd_limit(args):
    """One launch through a test supervisor with a low --tasks-max."""
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    out = os.path.join(args.results, "tasks-limit-" + time.strftime("%Y%m%d-%H%M%S"))
    dirs = {k: os.path.join(out, k) for k in ("carts", "results", "library", "downloads", "saves", "run")}
    for d in dirs.values():
        os.makedirs(d, exist_ok=True)
    shutil.copyfile(os.path.join(args.carts, args.cart), os.path.join(dirs["carts"], args.cart))
    st = Sup(args.socket).call("status")
    if st.get("state") != "idle":
        sys.exit(f"the console isn't idle ({st.get('state')}): quit the game first")
    sock = os.path.join(dirs["run"], "s.sock")
    unit = f"couchmix-tasks-limit-{os.getpid()}"
    supervisor = os.path.join(os.path.dirname(HERE), "supervisor", "couchmix_supervisor.py")
    cmd = ["systemd-run", "--user", "--collect", "--quiet", f"--unit={unit}", "-p", "Type=notify",
           "--setenv=WAYLAND_DISPLAY=" + os.environ.get("WAYLAND_DISPLAY", "wayland-0"),
           sys.executable, supervisor, "--socket", sock, "--runtime-dir", dirs["run"],
           "--carts", dirs["carts"], "--results", dirs["results"], "--library", dirs["library"],
           "--downloads", dirs["downloads"], "--saves", dirs["saves"], "--bwrap", args.bwrap,
           "--runner-arg=--fullscreen", "--focus", "none", "--tasks-max", str(args.tasks_max)]
    subprocess.run(cmd, check=True)
    res = {"tasks_max": args.tasks_max, "cart": args.cart, "unit": unit}
    try:
        sup = Sup(sock)
        sup.call("status", timeout=30)
        t0 = now()
        m = sup.mark()
        r = sup.call("launch", cart=args.cart)
        res["launch"] = r
        cg = None
        events = None
        while r.get("ok") and now() - t0 < args.timeout:
            cg = cg or scope_of(r["pid"])
            if cg:
                try:
                    with open(os.path.join(cg, "pids.events")) as f:
                        events = f.read().split()
                except OSError:
                    pass
            term = sup.wait(lambda e: e.get("event") == "terminated", m, 0.01)
            if term:
                res.update(ended_s=round(term["t_recv"] - t0, 2), reason=term.get("reason"),
                           detail=term.get("detail"), pids_events=events)
                break
        else:
            res["ended_s"] = None
        sup.call("quit")
        time.sleep(0.5)
        try:
            sup.call("sync_log")  # its log is written a moment after the events
        except (OSError, TimeoutError):
            pass
        evs = []
        with open(os.path.join(dirs["results"], "events.jsonl")) as f:
            for line in f:
                e = json.loads(line)
                if e["kind"] in ("launch", "kill", "terminated"):
                    evs.append({k: e.get(k) for k in ("kind", "reason", "detail", "rc", "tasks_peak",
                                                      "tasks_max_hits", "sig") if e.get(k) is not None})
        res["events"] = evs
        log = sorted(os.listdir(os.path.join(dirs["results"], "runs")))
        logs = [x for x in log if x.endswith(".log")]
        if logs:
            with open(os.path.join(dirs["results"], "runs", logs[-1]), errors="replace") as f:
                res["log_tail"] = f.read().splitlines()[-12:]
    finally:
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
    print(json.dumps(res, indent=2))
    with open(os.path.join(out, "result.json"), "w") as f:
        json.dump(res, f, indent=2)


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("command", choices=["measure", "limit"])
    p.add_argument("--list", default=os.path.join(HERE, "carts.json"))
    p.add_argument("--only", default="")
    p.add_argument("--dev", action="append", default=[],
                   help="measure this dev cart in --carts instead (repeatable; with --only, as well)")
    p.add_argument("--play", type=float, default=15.0, help="seconds of play with presses before Home")
    p.add_argument("--pads", type=int, default=1, help="uinput pads plugged in for the run")
    p.add_argument("--replug", action="store_true", help="unplug and plug back pad 0 mid-play")
    p.add_argument("--every", type=float, default=0.005, help="seconds between samples")
    p.add_argument("--launch-timeout", type=float, default=40)
    p.add_argument("--port", type=int, default=PORT,
                   help="measure: the loopback port the list's carts are served on (the sweep's: its games)")
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--carts", default=os.path.expanduser("~/couchmix/carts"))
    p.add_argument("--bwrap", default="bwrap", help="limit: the bwrap the test supervisor runs games with")
    p.add_argument("--tasks-max", type=int, default=8, help="limit: the test supervisor's --tasks-max")
    p.add_argument("--cart", default="probe.cmx", help="limit: the dev cart to launch")
    p.add_argument("--timeout", type=float, default=40, help="limit: seconds to wait for the end")
    args = p.parse_args()
    if args.command == "measure":
        cmd_measure(args)
    else:
        cmd_limit(args)


if __name__ == "__main__":
    main()
