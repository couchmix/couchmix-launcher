#!/usr/bin/env python3
"""pad_midgame_pi_test.py: a pad plugged in mid-game reaches the game, and
its Home doesn't (milestone 021).

Runs on the Pi against the live supervisor and couchmix-input, with fake
Bluetooth DualShock 4s from fake_pads.py going through the real
hid-playstation driver. probe4 plays with one pad; a second connects while
it runs. couchmix-input gives it the next slot and the game a clone of it,
which the game's SDL finds as it arrives (inotify on the jail's
/dev/input). Then, on the new pad, A and B: the probe logs each edge under
the pad's slot; and Home, which couchmix-input keeps from the game: the
game pauses and the probe sees no guide edge.

  ~/couchmix/venv/bin/python tests/pad_midgame_pi_test.py
"""

import glob
import json
import os
import re
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))
import fake_pads  # noqa: E402

RT = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
BTN_A, BTN_B, BTN_GUIDE = 1 << 0, 1 << 1, 1 << 14  # the probe's bits


def call(cmd, **kw):
    s = socket.socket(socket.AF_UNIX)
    s.connect(os.path.join(RT, "couchmix.sock"))
    s.sendall((json.dumps({"cmd": cmd, "t": time.monotonic(), **kw}) + "\n").encode())
    for line in s.makefile():
        m = json.loads(line)
        if m.get("reply_to") == cmd:
            s.close()
            return m
    return {}


def wait_state(want, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if call("status").get("state") == want:
            return True
        time.sleep(0.1)
    return False


def main():
    pads = fake_pads.Client(os.path.join(RT, "couchmix-fakepads.sock"))
    for p in ("m1", "m2"):
        pads.call("remove", id=p)
    time.sleep(0.5)
    if not pads.call("add", id="m1", kind="ds4", mac="aa:bb:cc:00:0a:01").get("ok"):
        print("could not add a fake pad")
        return 1
    time.sleep(2)  # the launcher numbers it
    call("force_quit")
    wait_state("idle")
    call("set_pause_mode", mode="coop")
    call("reset_failures", cart="probe4.cmx")
    call("launch", cart="probe4.cmx")
    if not wait_state("running"):
        print("probe4 never ran")
        return 1
    time.sleep(2)
    pads.call("add", id="m2", kind="ds4", mac="aa:bb:cc:00:0a:02")
    time.sleep(2.5)
    for button in ("south", "east"):
        pads.call("press", id="m2", button=button, hold_ms=120)
        time.sleep(0.4)
    pads.call("press", id="m2", button="home", hold_ms=120)
    paused = wait_state("paused", 3)
    call("resume")
    time.sleep(0.5)
    call("quit")
    wait_state("idle")
    for p in ("m1", "m2"):
        pads.call("remove", id=p)

    log = sorted(glob.glob(os.path.expanduser("~/couchmix/results/runs/*-probe4.log")))[-1]
    lines = open(log, errors="replace").read().splitlines()
    joined = [line for line in lines if line.startswith("probe: slot pad=1 connected=1")]
    edges = [int(m.group(1), 16) for line in lines
             if (m := re.match(r"probe: edge pad=1 .* buttons=0x([0-9a-f]+)", line))]
    guide = [line for line in lines if (m := re.search(r"probe: edge .*buttons=0x([0-9a-f]+)", line))
             and int(m.group(1), 16) & BTN_GUIDE]
    checks = {
        "the new pad is the game's pad 1": bool(joined),
        "its A reaches the game": any(e & BTN_A for e in edges),
        "its B reaches the game": any(e & BTN_B for e in edges),
        "its Home pauses the game": paused,
        "and never reaches it": not guide,
    }
    for name, ok in checks.items():
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}")
    print("  " + " / ".join(line for line in lines if line.startswith("probe: name pad=1")))
    failed = [n for n, ok in checks.items() if not ok]
    print("\nall checks passed" if not failed else f"\nFAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
