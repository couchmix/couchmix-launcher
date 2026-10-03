#!/usr/bin/env python3
"""How the dev console runs probe.wasc: frames per second and frame times
(p50, p99, max) from the run's .frames file, and the container's CPU, with
nobody watching and with a VNC viewer pulling every update the way Screen
Sharing does; then Home from F1, timed. Each output size gets a fresh
console. From the repo root, with the couchmix-dev image built:

  python3 dev/tests/measure.py [--modes 1920x1080,1280x720] [--seconds 10]
"""

import argparse
import threading
import time

from devconsole import Console, rfb
from test_console import is_menu, is_probe


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def cpu_usec(con):
    """CPU time the container has used: its cgroup's cpu.stat."""
    for line in con.read("/sys/fs/cgroup/cpu.stat").decode().splitlines():
        k, v = line.split()
        if k == "usage_usec":
            return int(v)


def frames_between(con, path, t0, t1):
    out = []
    for line in con.read(path).decode().splitlines():
        parts = line.split()
        if len(parts) == 2 and t0 * 1e6 <= int(parts[1]) <= t1 * 1e6:
            out.append(int(parts[1]))
    return out


def window(con, path, seconds, label):
    t0, c0 = con.clock(), cpu_usec(con)
    time.sleep(seconds)
    t1, c1 = con.clock(), cpu_usec(con)
    us = frames_between(con, path, t0, t1)
    gaps = [(b - a) / 1000 for a, b in zip(us, us[1:])]
    fps = (len(us) - 1) / ((us[-1] - us[0]) / 1e6)
    cpu = (c1 - c0) / 1e6 / (t1 - t0)
    print(f"  {label:<16} {fps:5.1f} fps  frame p50 {pct(gaps, 50):5.1f} ms  p99 {pct(gaps, 99):5.1f} ms"
          f"  max {max(gaps):5.1f} ms  CPU {cpu * 100:4.0f}% of a core")


class Viewer(threading.Thread):
    """Asks for an incremental update as soon as the last one arrives, as
    a VNC viewer on screen does."""

    def __init__(self, port):
        super().__init__(daemon=True)
        self.c = rfb.RFB(port=port)
        self.n, self.stop = 0, False

    def run(self):
        while not self.stop:
            self.c.request(incremental=True)
            self.c.update()
            self.n += 1


def measure(mode, seconds):
    print(f"{mode}:")
    con = Console("couchmix-dev-measure", "couchmix-dev-measure-state", mode=mode)
    con.kill()
    con.drop_volume()
    con.seed("probe.wasc")
    try:
        con.up()
        time.sleep(3)  # the launcher's first frames
        t0, c0 = con.clock(), cpu_usec(con)
        time.sleep(seconds / 2)
        print(f"  {'library, idle':<16} CPU {(cpu_usec(con) - c0) / 1e6 / (con.clock() - t0) * 100:4.0f}% of a core")
        assert con.sup("launch", cart="probe.wasc")["ok"]
        time.sleep(3)
        run = [e for e in con.jsonl("events.jsonl") if e.get("kind") == "launch"][-1]
        window(con, run["frames"], seconds, "probe, no viewer")
        v = Viewer(con.port)
        v.start()
        t = time.monotonic()
        window(con, run["frames"], seconds, "probe, viewer")
        print(f"  {'':<16} the viewer got {v.n / (time.monotonic() - t):.1f} updates/s")
        v.stop = True
        v.join(5)
        v.c.close()
        # F1 to the Home menu, three times: from the key's command to the
        # launcher's painted menu (container clock), and from the key sent
        # to the menu seen over VNC (the Mac's clock).
        c = con.vnc()
        for _ in range(3):
            c.wait(is_probe, timeout=5)
            since = con.clock()
            t = time.monotonic()
            c.tap("F1", hold=0.02)
            seen = c.wait(is_menu, timeout=5, every=0.01) and time.monotonic() - t
            cmd = [e for e in con.jsonl("events.jsonl", since) if e.get("cmd") == "home"][0]
            painted = [e for e in con.jsonl("launcher.jsonl", since)
                       if e.get("kind") == "painted" and e.get("state") == "paused"][0]
            print(f"  F1 to menu: painted {(painted['t'] - cmd['t_client']) * 1000:5.1f} ms after the"
                  f" keybind's command; seen over VNC {seen * 1000:5.0f} ms after the key")
            c.tap("Return")
            time.sleep(0.5)
        c.close()
    finally:
        con.kill()
        con.drop_volume()


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--modes", default="1920x1080,1280x720")
    p.add_argument("--seconds", type=float, default=10.0)
    a = p.parse_args()
    for mode in a.modes.split(","):
        measure(mode, a.seconds)


if __name__ == "__main__":
    main()
