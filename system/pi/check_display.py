#!/usr/bin/env python3
"""Check physical scanout across resolution, Home/Resume and wake transitions.

Run as the console user with a game running on the test display:
  PYTHONPATH=~/couchmix-system python3 check_display.py --cycles 3

No screencopy is taken: it can hide the oversized-plane defect. Mode choices
are trials and are reverted, including after a failed check. The optional
recovery exercise supplies the captured mismatch to the real recovery path;
it does not manufacture a bad hardware plane.
"""

import argparse
import json
import os
import socket
import sys
import time

from couchmix_system.display import Display, Randr
from couchmix_system.scanout import Scanout


def call(name, command):
    path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), name)
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(15)
        connection.connect(path)
        connection.sendall((json.dumps(command) + "\n").encode())
        with connection.makefile("r") as lines:
            for line in lines:
                reply = json.loads(line)
                if reply.get("reply_to") == command["cmd"]:
                    if not reply.get("ok"):
                        raise RuntimeError(str(reply))
                    return reply
    raise RuntimeError(f"No reply to {command['cmd']}")


def sample(probe, output, mode, label, seconds):
    time.sleep(0.5)
    count, deadline = 0, time.monotonic() + seconds
    while time.monotonic() < deadline:
        observed = probe.read(output)
        if observed is None:
            raise RuntimeError(f"No physical scanout: {probe.error}")
        width, height = observed["mode"]
        x, y, drawn_width, drawn_height = observed["destination"]
        if [width, height] != mode or x != 0 or y != 0 or (drawn_width, drawn_height) != (width, height):
            raise AssertionError(observed)
        print(json.dumps({"check": label, **observed}), flush=True)
        count += 1
        time.sleep(0.1)
    return count


def exercise_recovery(output):
    class Settings:
        data = {"display": {"overrides": {}}}

    class CapturedMismatch:
        def read(self, name):
            if name != output:
                return None
            return {"connector": 35, "crtc": 94, "plane": 83, "fb": 686,
                    "mode": [1920, 1080], "destination": [0, 0, 3840, 2160]}

    records = []
    display = Display(Randr(), Settings(), lambda kind, **fields: records.append({"kind": kind, **fields}),
                      time.monotonic, scanout=CapturedMismatch())
    display.refresh("recovery_check")
    repairs = [r for r in records if r["kind"] == "scanout_recovery" and r["output"] == output]
    if len(repairs) != 1 or not repairs[0]["ok"]:
        raise AssertionError(records)
    print(json.dumps({"injected_observation": True, **repairs[0]}), flush=True)


def restore_display():
    errors = []
    for command in ({"cmd": "revert_mode"}, {"cmd": "screen_power", "on": True}):
        try:
            call("couchmix-system.sock", command)
        except (OSError, RuntimeError) as error:
            errors.append(str(error))
    try:
        if call("couchmix.sock", {"cmd": "status"})["state"] == "paused":
            call("couchmix.sock", {"cmd": "resume"})
    except (OSError, RuntimeError) as error:
        errors.append(str(error))
    if errors:
        print(json.dumps({"cleanup_errors": errors}), file=sys.stderr)
        raise RuntimeError("Could not restore the display and game")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=1.5)
    parser.add_argument("--output", default="HDMI-A-1")
    parser.add_argument("--exercise-recovery", action="store_true")
    args = parser.parse_args()
    if args.cycles < 1 or args.seconds <= 0:
        parser.error("cycles and seconds must be positive")
    state = call("couchmix-system.sock", {"cmd": "status"})
    if state["display"]["trial"]:
        raise RuntimeError("Finish the current display trial first")
    output = next(o for o in state["display"]["outputs"] if o["name"] == args.output)
    if output["mode"]["id"] != "1920x1080@60000":
        raise RuntimeError("This regression requires an initial 1080p60 mode")
    modes = ("3840x2160@30000", "1920x1080@60000", "1280x720@60000", "1920x1080@60000")
    if not set(modes).issubset({m["id"] for m in output["modes"]}):
        raise RuntimeError("This display does not offer the regression modes")
    game = call("couchmix.sock", {"cmd": "status"})
    if game["state"] != "running":
        raise RuntimeError("Start a game before this check")
    probe, samples = Scanout(), 0
    try:
        for cycle in range(args.cycles):
            for mode in modes:
                call("couchmix-system.sock", {"cmd": "set_mode", "output": args.output, "mode": mode})
                dimensions = [int(v) for v in mode.split("@")[0].split("x")]
                samples += sample(probe, args.output, dimensions, f"cycle-{cycle}-{mode}", args.seconds)
        call("couchmix.sock", {"cmd": "home"})
        call("couchmix-system.sock", {"cmd": "screen_power", "on": False})
        call("couchmix-system.sock", {"cmd": "screen_power", "on": True})
        samples += sample(probe, args.output, [1920, 1080], "wake", args.seconds)
        call("couchmix.sock", {"cmd": "resume"})
        samples += sample(probe, args.output, [1920, 1080], "resume", args.seconds)
        if args.exercise_recovery:
            exercise_recovery(args.output)
            samples += sample(probe, args.output, [1920, 1080], "after-recovery", args.seconds)
    finally:
        restore_display()
    print(json.dumps({"result": "passed", "physical_samples": samples, "cycles": args.cycles}), flush=True)


if __name__ == "__main__":
    main()
