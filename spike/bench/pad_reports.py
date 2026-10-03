#!/usr/bin/env python3
"""pad_reports.py: how often each gamepad's reports arrive, and the gaps.

Reads every gamepad evdev node (or the ones named) without grabbing them and
logs one line per report with its kernel timestamp. Pads that stream with
nobody touching them (Switch and PlayStation pads, through their motion
sensor node, "... (IMU)" or "... Motion Sensors") give a report interval and
gap histogram hands-off.

  pad_reports.py record --seconds 600 --out reports.jsonl [--node event7 ...]
  pad_reports.py analyze reports.jsonl [--gap-ms 100]

Timestamps: the nodes are switched to CLOCK_MONOTONIC (EVIOCSCLOCKID), the
clock the supervisor, the launcher and the runner's heartbeat use, so a
report lines up with a Home press or a frame. The first line records the
offset to CLOCK_REALTIME, which btmon stamps with.

hid-nintendo emits each Bluetooth report as three SYN_REPORT frames back to
back on the IMU node (one per IMU sample), so frames less than 2 ms apart are
grouped into one report. Use the event times, not MSC_TIMESTAMP, which the
driver makes up.
"""

import argparse
import fcntl
import json
import os
import select
import statistics
import struct
import sys
import time

from evdev import InputDevice, ecodes as e, list_devices

EVIOCSCLOCKID = 0x400445A0  # _IOW('E', 0xa0, int)
GROUP_S = 0.002


def is_pad(dev):
    caps = dev.capabilities()
    keys = caps.get(e.EV_KEY, [])
    absx = [a for a, _ in caps.get(e.EV_ABS, [])] if caps.get(e.EV_ABS) else []
    gamepad = e.BTN_SOUTH in keys or e.BTN_GAMEPAD in keys
    motion = e.INPUT_PROP_ACCELEROMETER in dev.input_props()
    return gamepad or (motion and e.ABS_X in absx)


def record(args):
    paths = [f"/dev/input/{n}" for n in args.node] if args.node else list_devices()
    devs = []
    for p in paths:
        try:
            d = InputDevice(p)
        except OSError:
            continue
        if args.node or is_pad(d):
            try:
                fcntl.ioctl(d.fd, EVIOCSCLOCKID, struct.pack("i", time.CLOCK_MONOTONIC))
            except OSError:
                pass
            devs.append(d)
    if not devs:
        print("no gamepad nodes found", file=sys.stderr)
        return 1
    out = open(args.out, "w", buffering=1)
    out.write(json.dumps({"kind": "start", "monotonic": time.monotonic(),
                          "realtime": time.time(),
                          "nodes": {os.path.basename(d.path): {"name": d.name, "uniq": d.uniq,
                                                               "phys": d.phys} for d in devs}}) + "\n")
    by_fd = {d.fd: d for d in devs}
    end = time.monotonic() + args.seconds
    while time.monotonic() < end:
        r, _, _ = select.select(list(by_fd), [], [], 0.5)
        for fd in r:
            d = by_fd[fd]
            try:
                for ev in d.read():
                    if ev.type == e.EV_SYN and ev.code == e.SYN_REPORT:
                        out.write(f'{{"n":"{os.path.basename(d.path)}","t":{ev.timestamp():.6f}}}\n')
                    elif ev.type == e.EV_SYN and ev.code == e.SYN_DROPPED:
                        out.write(f'{{"n":"{os.path.basename(d.path)}","t":{ev.timestamp():.6f},"dropped":1}}\n')
            except OSError:
                del by_fd[fd]  # the pad went away
                out.write(json.dumps({"kind": "gone", "n": os.path.basename(d.path),
                                      "t": time.monotonic()}) + "\n")
        if not by_fd:
            break
    return 0


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100 * len(xs)))] if xs else None


def analyze(args):
    per = {}
    names = {}
    for line in open(args.file):
        r = json.loads(line)
        if r.get("kind") == "start":
            names = r["nodes"]
            continue
        if "n" in r and "t" in r and "kind" not in r:
            per.setdefault(r["n"], []).append(r["t"])
    result = {}
    for node, ts in sorted(per.items()):
        reports = []
        for t in ts:
            if not reports or t - reports[-1] >= GROUP_S:
                reports.append(t)
        iv = [(b - a) * 1000 for a, b in zip(reports, reports[1:])]
        if not iv:
            continue
        gaps = [x for x in iv if x > args.gap_ms]
        result[node] = {
            "name": names.get(node, {}).get("name"),
            "reports": len(reports),
            "seconds": round(reports[-1] - reports[0], 1),
            "interval_ms_median": round(statistics.median(iv), 2),
            "interval_ms_p90": round(pct(iv, 90), 2),
            "interval_ms_p99": round(pct(iv, 99), 2),
            "interval_ms_max": round(max(iv), 1),
            f"gaps_over_{args.gap_ms:g}ms": len(gaps),
            "gaps_over_40ms": len([x for x in iv if x > 40]),
        }
    print(json.dumps(result, indent=2))
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--seconds", type=float, default=60)
    r.add_argument("--out", required=True)
    r.add_argument("--node", action="append", default=[], help="eventN (default: every pad)")
    a = sub.add_parser("analyze")
    a.add_argument("file")
    a.add_argument("--gap-ms", type=float, default=100)
    args = p.parse_args()
    return record(args) if args.cmd == "record" else analyze(args)


if __name__ == "__main__":
    sys.exit(main())
