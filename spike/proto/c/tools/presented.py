#!/usr/bin/env python3
"""Presentation feedback for slice C, from the launcher's WAYLAND_DEBUG log.

Chromium asks for wp_presentation feedback on every frame it commits, and
WAYLAND_DEBUG=client prints both the requests and the compositor's
"presented" events, which carry the CLOCK_MONOTONIC time the frame reached
the screen. So with the launcher's stderr in a file this gives real frame
pacing and real time-to-screen, not the page's rAF timestamps.

  presented.py LAUNCHER.wl [--results DIR]

Prints JSON: frame intervals per burst of frames (presents less than 100 ms
apart), and with --results (launcher.jsonl, events.jsonl): for each Home
press the first frame presented after it, how far each "painted" record is
from the frame it stood for, and the surface commits made while the window
was hidden. The log's own "[ms]" stamps are wall-clock and wrap; they are
mapped onto CLOCK_MONOTONIC through the presented events.
"""

import argparse
import json
import os
import re

PRESENTED = re.compile(r"^\[\s*(\d+)\.(\d+)\]\s+wp_presentation_feedback[#@]\d+\.presented\("
                       r"(\d+), (\d+), (\d+), (\d+), (\d+), (\d+), (\d+)\)")
STAMP = re.compile(r"^\[\s*(\d+)\.(\d+)\]")
REQUEST = re.compile(r"->\s+wl_surface[#@]\d+\.(commit|attach)\(")


def parse(path):
    """([presented monotonic s], [(request kind, log ms)], refresh ns, offset ms)."""
    presents, requests, refresh, offsets = [], [], 0, []
    with open(path, errors="replace") as f:
        for line in f:
            m = PRESENTED.match(line)
            if m:
                log_ms = int(m.group(1)) + int(m.group(2)) / 1000
                sec = (int(m.group(3)) << 32) + int(m.group(4))
                t = sec + int(m.group(5)) / 1e9
                presents.append(t)
                refresh = int(m.group(6)) or refresh
                offsets.append(log_ms - t * 1000)
                continue
            r = REQUEST.search(line)
            if r:
                s = STAMP.match(line)
                if s:
                    requests.append((r.group(1), int(s.group(1)) + int(s.group(2)) / 1000))
    # The event is logged a little after it was presented: the smallest gap
    # is the closest to the clocks' real offset.
    offset = min(offsets) if offsets else None
    return presents, requests, refresh, offset


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, round(p / 100 * (len(xs) - 1))))]


def bursts(presents, refresh_ns, gap=0.1):
    nominal = refresh_ns / 1e6 if refresh_ns else None
    out, cur = [], []
    for t in presents:
        if cur and t - cur[-1] > gap:
            out.append(cur)
            cur = []
        cur.append(t)
    if cur:
        out.append(cur)
    res = []
    for b in out:
        if len(b) < 3:
            continue
        iv = [(y - x) * 1000 for x, y in zip(b, b[1:])]
        nom = nominal or pct(iv, 50)
        res.append({"start": round(b[0], 3), "frames": len(b), "seconds": round(b[-1] - b[0], 3),
                    "p50_ms": round(pct(iv, 50), 2), "p95_ms": round(pct(iv, 95), 2),
                    "p99_ms": round(pct(iv, 99), 2), "max_ms": round(max(iv), 2),
                    "dropped": sum(max(0, round(d / nom) - 1) for d in iv)})
    return res


def read_jsonl(path):
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def first_after(presents, t):
    return next((p for p in presents if p > t), None)


def analyse(wl, results=None):
    presents, requests, refresh, offset = parse(wl)
    out = {"presented": len(presents), "refresh_ns": refresh, "bursts": bursts(presents, refresh)}
    if not results:
        return out
    launcher = read_jsonl(os.path.join(results, "launcher.jsonl"))
    events = read_jsonl(os.path.join(results, "events.jsonl"))
    homes = [e.get("t_press") or e["t"] for e in events if e.get("kind") == "pause"]
    lat = []
    for t in homes:
        p = first_after(presents, t)
        if p is not None and p - t < 2:
            lat.append(round((p - t) * 1000, 1))
    out["home_to_presented_ms"] = {"n": len(lat), "p50": pct(lat, 50), "p95": pct(lat, 95),
                                   "max": max(lat) if lat else None, "all": lat}
    # How the page's "painted" (double rAF) compares with the first frame
    # presented after the state change it reports. Negative: logged early.
    gaps, state_t = [], None
    for e in launcher:
        if e.get("kind") == "state":
            state_t = e["t"]
        elif e.get("kind") == "painted" and state_t is not None:
            p = first_after(presents, state_t)
            if p is not None and p - state_t < 2:
                gaps.append(round((e["t"] - p) * 1000, 1))
            state_t = None
    out["painted_minus_presented_ms"] = {"n": len(gaps), "p50": pct(gaps, 50), "min": min(gaps) if gaps else None,
                                         "max": max(gaps) if gaps else None}
    if offset is not None:
        hidden, since = [], None
        for e in launcher:
            if e.get("kind") == "window_hidden":
                since = e["t"]
            elif e.get("kind") == "window_shown" and since is not None:
                a, b = since * 1000 + offset, e["t"] * 1000 + offset
                n = [k for k, ms in requests if a + 5 < ms < b - 5]
                hidden.append({"seconds": round(e["t"] - since, 2), "commits": n.count("commit"),
                               "attaches": n.count("attach"),
                               "presented": len([p for p in presents if since + 0.005 < p < e["t"] - 0.005])})
                since = None
        out["while_hidden"] = hidden
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("wl")
    p.add_argument("--results")
    a = p.parse_args()
    print(json.dumps(analyse(a.wl, a.results), indent=2))


if __name__ == "__main__":
    main()
