#!/usr/bin/env python3
"""Drives slice B in the Docker sim and checks it (see sim-run.sh).

  screens  against tests/fake_library_supervisor.py, with presses from a
           fake couchmix-input socket: every screen, screenshotted.
  real     against the real supervisor, couchmix-input and runner: launch
           probe.wasc from the launcher (keys through wtype), then Home and
           Resume through the supervisor socket, timing Home to the painted
           menu and checking nothing is drawn while the game is in front.
  systemd  under the user manager (sim-systemd.sh): the unit, kill and
           restart, a restart while a game is in front, install-pi.sh.

Writes screenshots and summary.json to --out.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "launcher"))
import osk  # noqa: E402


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
    except FileNotFoundError:
        pass
    return out


class Sup:
    """A supervisor client: commands and their replies, and state events."""

    def __init__(self, path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        for _ in range(100):
            try:
                self.sock.connect(path)
                break
            except OSError:
                time.sleep(0.1)
        self.lock = threading.Condition()
        self.msgs = []
        threading.Thread(target=self.reader, daemon=True).start()

    def reader(self):
        buf = b""
        while True:
            data = self.sock.recv(65536)
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                with self.lock:
                    msg["_t"] = time.monotonic()
                    self.msgs.append(msg)
                    self.lock.notify_all()

    def wait(self, pred, since, timeout):
        deadline = time.monotonic() + timeout
        with self.lock:
            while True:
                for m in self.msgs:
                    if m["_t"] >= since and pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.lock.wait(left)

    def call(self, cmd, timeout=5, **kw):
        t = time.monotonic()
        self.sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        return self.wait(lambda m: m.get("reply_to") == cmd, t, timeout)

    def wait_state(self, state, since, timeout=15):
        return self.wait(lambda m: m.get("event") == "state" and m.get("state") == state, since, timeout)


class FakeInput:
    """Stands in for couchmix-input's socket: one pad, presses on demand."""

    def __init__(self, path):
        if os.path.exists(path):
            os.unlink(path)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        self.clients = []
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            c, _ = self.srv.accept()
            self.clients.append(c)
            self.send(c, {"event": "pads", "t": time.monotonic(), "pads": [
                {"key": "sim/pad0", "slot": 0, "name": "Sim Pad", "battery": None,
                 "has_home": True, "silent": False}]})

    def send(self, c, msg):
        try:
            c.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    def press(self, action, gap=0.12):
        t = time.monotonic()
        for c in list(self.clients):
            self.send(c, {"event": "press", "t": t, "action": action, "slot": 0, "key": "sim/pad0",
                          "repeat": False, "via": "button"})
            self.send(c, {"event": "release", "t": t, "action": action, "slot": 0, "key": "sim/pad0"})
        time.sleep(gap)
        return t


class Ctx:
    def __init__(self, args):
        self.args = args
        os.makedirs(args.out, exist_ok=True)
        self.log_path = os.path.join(args.results, "launcher.jsonl")
        self.summary = {}

    def events(self, since=0.0):
        return read_jsonl(self.log_path, since)

    def wait_log(self, kind, since, timeout=5.0, **match):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for e in self.events(since):
                if e["kind"] == kind and all(e.get(k) == v for k, v in match.items()):
                    return e
            time.sleep(0.01)
        return None

    def shot(self, name):
        subprocess.run(["grim", os.path.join(self.args.out, name + ".png")], capture_output=True)
        print("screenshot", name, flush=True)

    def launcher_pid(self):
        r = subprocess.run(["pgrep", "-f", "couchmix_launcher_b.py"], capture_output=True, text=True)
        pids = [int(p) for p in r.stdout.split()]
        return pids[0] if pids else None

    def proc_stats(self, pid):
        """(cpu seconds, voluntary + involuntary switches over all threads)."""
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().rsplit(")", 1)[1].split()
        cpu = (int(parts[11]) + int(parts[12])) / os.sysconf("SC_CLK_TCK")
        switches = 0
        for tid in os.listdir(f"/proc/{pid}/task"):
            try:
                with open(f"/proc/{pid}/task/{tid}/status") as f:
                    for line in f:
                        if line.startswith(("voluntary_ctxt_switches", "nonvoluntary_ctxt_switches")):
                            switches += int(line.split()[1])
            except OSError:
                pass
        return cpu, switches

    def memory(self, pid):
        out = {}
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith(("VmRSS", "VmHWM", "Threads")):
                    k, v = line.split(":", 1)
                    out[k] = v.strip()
        try:
            with open(f"/proc/{pid}/smaps_rollup") as f:
                for line in f:
                    if line.startswith(("Pss:", "Pss_Anon", "Pss_File")):
                        k, v = line.split(":", 1)
                        out[k] = v.strip()
        except OSError:
            pass
        return out

    def top_mappings(self, pid, n=12):
        """The biggest mappings by RSS, summed per file (anon and heap as
        [anon]), in MB."""
        sizes, cur = {}, None
        with open(f"/proc/{pid}/smaps") as f:
            for line in f:
                parts = line.split()
                if "-" in parts[0] and len(parts) >= 5 and ":" in parts[3]:
                    cur = parts[5] if len(parts) > 5 else "[anon]"
                elif parts[0] == "Rss:":
                    sizes[cur] = sizes.get(cur, 0) + int(parts[1])
        top = sorted(sizes.items(), key=lambda kv: -kv[1])[:n]
        return {os.path.basename(k): round(v / 1024, 1) for k, v in top}

    def hidden_frames(self, since=0.0):
        """Frames drawn while a game was in front: hidden_frame records
        (synced after the launcher knew), and the swap counter across each
        launching/running stretch, which also counts a frame already in
        flight when the state changed (the fake supervisor answers resume
        in under a millisecond, before the clearing frame is out)."""
        evs = self.events(since)
        hidden = [e for e in evs if e["kind"] == "hidden_frame"]
        states = [e for e in evs if e["kind"] == "state"]
        moved = 0
        for a, b in zip(states, states[1:]):
            if a["state"] in ("launching", "running") and a.get("swaps") is not None:
                moved += b["swaps"] - a["swaps"]
        return len(hidden), moved

    def save(self):
        with open(os.path.join(self.args.out, "summary.json"), "w") as f:
            json.dump(self.summary, f, indent=2)
        print(json.dumps(self.summary, indent=2))


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def screens(ctx):
    a = ctx.args
    pad = FakeInput(a.input_socket)
    sup = Sup(a.socket)
    start = ctx.wait_log("first_frame", 0, timeout=20)
    if not start:
        sys.exit("no first frame")
    time.sleep(2.0)  # covers load asynchronously
    pid = ctx.launcher_pid()
    ctx.summary["memory_at_start"] = ctx.memory(pid)
    ctx.shot("01-library")
    for act in ("right", "right", "down"):
        pad.press(act, gap=0.25)
    time.sleep(0.4)
    ctx.shot("02-library-focus-moved")
    pad.press("confirm", gap=0.6)
    ctx.shot("03-game-page")
    pad.press("right", gap=0.2)
    pad.press("down", gap=0.2)
    pad.press("down", gap=0.5)
    ctx.shot("04-game-page-scrolled")
    pad.press("back", gap=0.4)
    for act in ("down",) * 3 + ("right",) * 5:
        pad.press(act, gap=0.08)
    time.sleep(0.3)
    pad.press("confirm", gap=0.6)
    ctx.shot("05-keyboard")
    url = "https://github.com/example/rocket/releases/download/v1.0/rocket.wasc"
    presses = osk.plan(url)
    for act in presses[:-1]:
        pad.press(act, gap=0.03)
    time.sleep(0.4)
    ctx.shot("06-keyboard-typed")
    t = pad.press("start", gap=0.1)
    ctx.summary["add_reply"] = bool(ctx.wait_log("add_reply", t, timeout=5))
    time.sleep(0.6)
    ctx.shot("07-added-page-toast")
    pad.press("back", gap=0.4)
    # Back to the first tile (Probe, installed in the fake library) and play.
    for act in ("up",) * 3 + ("left",) * 5:
        pad.press(act, gap=0.08)
    time.sleep(0.3)
    pad.press("confirm", gap=0.5)
    m = time.monotonic()
    pad.press("confirm", gap=0.1)  # Play
    ctx.summary["fake_running"] = bool(sup.wait_state("running", m, 5))
    time.sleep(1.0)
    m = time.monotonic()
    sup.call("home", t=m)
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    ctx.summary["fake_home_to_painted_ms"] = round((p["t"] - m) * 1000, 1) if p else None
    time.sleep(0.5)
    ctx.shot("08-home-menu")
    pad.press("down", gap=0.4)
    ctx.shot("09-home-menu-focus-moved")
    pad.press("up", gap=0.2)
    m = time.monotonic()
    pad.press("confirm", gap=0.1)  # Resume
    ctx.summary["fake_resumed"] = bool(sup.wait_state("running", m, 3))
    time.sleep(0.5)
    m = time.monotonic()
    sup.call("home", t=m)
    ctx.wait_log("painted", m, timeout=3, state="paused")
    time.sleep(0.4)
    pad.press("down", gap=0.1)
    m = time.monotonic()
    pad.press("confirm", gap=0.1)  # Quit to library
    ctx.summary["fake_quit_to_idle"] = bool(sup.wait_state("idle", m, 8))
    time.sleep(1.0)
    ctx.shot("10-page-after-quit")
    pad.press("back", gap=0.5)
    # A toast on the library.
    sup.call("fake", op="event", event={"event": "download", "id": "nope", "state": "installed"})
    time.sleep(0.6)
    ctx.shot("11-library-toast")
    # Browse for a while, for frame stats and memory after use.
    for i in range(40):
        pad.press(("right", "down", "left", "up")[i % 4], gap=0.2)
    time.sleep(3.5)
    ctx.summary["memory_after_browsing"] = ctx.memory(pid)
    ctx.summary["hidden_frames"], ctx.summary["swaps_during_game_states"] = ctx.hidden_frames()
    ctx.summary["frames"] = [e for e in ctx.events() if e["kind"] == "frames"][-6:]
    ctx.save()


def wtype(*keys):
    for k in keys:
        subprocess.run(["wtype", "-k", k], capture_output=True)
        time.sleep(0.15)


def real(ctx):
    a = ctx.args
    sup = Sup(a.socket)
    if not ctx.wait_log("first_frame", 0, timeout=20):
        sys.exit("no first frame")
    time.sleep(2.0)
    pid = ctx.launcher_pid()
    ctx.summary["memory_at_start"] = ctx.memory(pid)
    c0, s0 = ctx.proc_stats(pid)
    time.sleep(5)
    c1, s1 = ctx.proc_stats(pid)
    ctx.summary["library_animating_5s"] = {"cpu_s": round(c1 - c0, 2), "switches": s1 - s0}
    ctx.shot("r1-library-dev-carts")
    carts = (sup.call("list") or {}).get("carts") or []
    lib_games = (sup.call("library") or {}).get("games") or []
    idx = len(lib_games) + carts.index("probe.wasc") if "probe.wasc" in carts else None
    if idx is None:
        sys.exit(f"no probe.wasc in {carts}")
    # The tile, its page, Play. wtype can drop a key, so each move is
    # checked against the launcher's focus_moved.
    at = 0
    for _ in range(4 * idx + 4):
        if at == idx:
            break
        m = time.monotonic()
        wtype("Right")
        e = ctx.wait_log("focus_moved", m, timeout=1.0, screen="library")
        if e:
            at = e["to"]
    if at != idx:
        sys.exit(f"couldn't move the focus to tile {idx}")
    wtype("Return")
    time.sleep(0.6)
    ctx.shot("r2-probe-page")
    # Nothing moves on a game page: the launcher should sleep.
    c0, s0 = ctx.proc_stats(pid)
    time.sleep(5)
    c1, s1 = ctx.proc_stats(pid)
    ctx.summary["static_page_5s"] = {"cpu_s": round(c1 - c0, 2), "switches": s1 - s0}
    m = time.monotonic()
    wtype("Return")
    if not sup.wait_state("running", m, 20):
        sys.exit("probe didn't start")
    time.sleep(2.0)
    ctx.shot("r3-game-in-front")
    c0, s0 = ctx.proc_stats(pid)
    time.sleep(10)
    c1, s1 = ctx.proc_stats(pid)
    ctx.summary["hidden_10s"] = {"cpu_s": round(c1 - c0, 2), "switches": s1 - s0}
    lat, focus = [], []
    for i in range(a.cycles):
        m = time.monotonic()
        sup.call("home", t=m)
        p = ctx.wait_log("painted", m, timeout=3, state="paused")
        if p:
            lat.append(p["t"] - m)
        if i == 0:
            time.sleep(0.4)
            ctx.shot("r4-home-over-paused-game")
        time.sleep(0.5)
        m = time.monotonic()
        if i % 2:
            sup.call("resume", t=m)
        else:
            wtype("Return")  # Resume, the menu's first item
        if not sup.wait_state("running", m, 3):
            ctx.summary["resume_failed_cycle"] = i
            break
        r = subprocess.run(["wlrctl", "toplevel", "find", "app_id:couchmix-game", "state:active"])
        focus.append(r.returncode == 0)
        time.sleep(0.6)
        if i == 0:
            ctx.shot("r5-resumed")
    ctx.summary["home_to_painted_ms"] = {"n": len(lat), "p50": round(pct(lat, 50) * 1000, 1) if lat else None,
                                         "p95": round(pct(lat, 95) * 1000, 1) if lat else None,
                                         "max": round(max(lat) * 1000, 1) if lat else None}
    ctx.summary["game_focused_after_resume"] = all(focus) if focus else None
    # Quit from the menu: Home, down, A.
    m = time.monotonic()
    sup.call("home", t=m)
    ctx.wait_log("painted", m, timeout=3, state="paused")
    time.sleep(0.4)
    wtype("Down", "Return")
    if not sup.wait_state("idle", m, 10):
        ctx.summary["quit"] = "no idle"
    p = ctx.wait_log("painted", m, timeout=3, state="idle")
    ctx.summary["quit_to_library_painted"] = bool(p)
    time.sleep(1.0)
    ctx.shot("r6-after-quit")
    ctx.summary["memory_after"] = ctx.memory(pid)
    ctx.summary["top_mappings_mb"] = ctx.top_mappings(pid)
    ctx.summary["hidden_frames"], ctx.summary["swaps_during_game_states"] = ctx.hidden_frames()
    ctx.summary["frames"] = [e for e in ctx.events() if e["kind"] == "frames"][-4:]
    ctx.save()


def systemctl(*args):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)


def active(unit):
    return systemctl("is-active", unit).stdout.strip()


def restart_timing(ctx, unit, content=True):
    """Kill the unit; seconds to launcher_start, first_frame and (unless a
    game is in front) first_content, the first frame with the library."""
    t = time.monotonic()
    systemctl("kill", "-s", "KILL", unit)
    s = ctx.wait_log("launcher_start", t, timeout=15)
    f = ctx.wait_log("first_frame", t, timeout=15)
    c = ctx.wait_log("first_content", t, timeout=15 if content else 2)
    return {"launcher_start_s": round(s["t"] - t, 3) if s else None,
            "first_frame_s": round(f["t"] - t, 3) if f else None,
            "first_content_s": round(c["t"] - t, 3) if c else None}


def systemd_checks(ctx):
    """Under the user manager (sim-systemd.sh): the unit, its conflict with
    the stand-in, kill-and-restart, a restart while a game is in front, and
    install-pi.sh's --as-launcher drop-in."""
    a = ctx.args
    s = ctx.summary
    if not ctx.wait_log("first_frame", 0, timeout=20):
        sys.exit("no first frame from couchmix-launcher-b.service")
    s["app_id"] = subprocess.run(["wlrctl", "toplevel", "list"], capture_output=True, text=True).stdout.strip()
    systemctl("start", "couchmix-launcher.service")
    time.sleep(2)
    s["conflict_start_standin"] = {"b": active("couchmix-launcher-b.service"),
                                   "standin": active("couchmix-launcher.service")}
    systemctl("start", "couchmix-launcher-b.service")
    time.sleep(2)
    s["conflict_start_b"] = {"b": active("couchmix-launcher-b.service"),
                             "standin": active("couchmix-launcher.service")}
    time.sleep(1)
    s["kill_restart"] = [restart_timing(ctx, "couchmix-launcher-b.service") for _ in range(3)]
    # Killed while a game is in front: it comes back, draws its first frame
    # (clear) and nothing else, and Home still works.
    sup = Sup(a.socket)
    m = time.monotonic()
    sup.call("launch", cart="probe.wasc")
    s["game_running"] = bool(sup.wait_state("running", m, 20))
    time.sleep(1)
    t = time.monotonic()
    s["restart_under_game"] = restart_timing(ctx, "couchmix-launcher-b.service", content=False)
    time.sleep(1)
    evs = ctx.events(t)
    s["restart_under_game"]["hidden_frames"] = len([e for e in evs if e["kind"] == "hidden_frame"])
    r = subprocess.run(["wlrctl", "toplevel", "find", "app_id:couchmix-game", "state:active"])
    s["restart_under_game"]["game_kept_focus"] = r.returncode == 0
    ctx.shot("s1-after-restart-under-game")
    m = time.monotonic()
    sup.call("home", t=m)
    p = ctx.wait_log("painted", m, timeout=3, state="paused")
    s["restart_under_game"]["home_painted_ms"] = round((p["t"] - m) * 1000, 1) if p else None
    time.sleep(0.5)
    ctx.shot("s2-home-after-restart")
    m = time.monotonic()
    sup.call("force_quit")
    sup.wait_state("idle", m, 10)
    # install-pi.sh --as-launcher: couchmix-launcher.service runs B.
    systemctl("stop", "couchmix-launcher-b.service")
    r = subprocess.run(["bash", os.path.join(HERE, "install-pi.sh"), "--units-only", "--as-launcher"],
                       capture_output=True, text=True)
    s["as_launcher_install"] = r.returncode
    t = time.monotonic()
    systemctl("start", "couchmix-launcher.service")
    f = ctx.wait_log("first_frame", t, timeout=15)
    pids = subprocess.run(["pgrep", "-f", "couchmix_launcher_b.py"], capture_output=True, text=True).stdout.split()
    s["as_launcher"] = {"first_frame": bool(f), "runs_b": bool(pids)}
    time.sleep(1)
    s["as_launcher"]["kill_restart"] = restart_timing(ctx, "couchmix-launcher.service")
    r = subprocess.run(["bash", os.path.join(HERE, "install-pi.sh"), "--units-only", "--restore-launcher"],
                       capture_output=True, text=True)
    time.sleep(2)
    pids = subprocess.run(["pgrep", "-f", "launcher/couchmix_launcher.py"], capture_output=True, text=True).stdout.split()
    s["restore_launcher"] = {"rc": r.returncode, "standin_running": bool(pids)}
    ctx.save()


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["screens", "real", "systemd"])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--results", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--cycles", type=int, default=10)
    a = p.parse_args()
    ctx = Ctx(a)
    {"screens": screens, "real": real, "systemd": systemd_checks}[a.mode](ctx)


if __name__ == "__main__":
    main()
