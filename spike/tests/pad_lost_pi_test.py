#!/usr/bin/env python3
"""pad_lost_pi_test.py: a pad that drops mid-game pauses it (milestone 002, task 4).

Runs on the Pi against the live supervisor and launcher with fake Bluetooth
pads (fake_pads.py). A real pad that goes out of range stays "connected"
for the link supervision timeout; the fake's silent mode is that: no
reports, device still there.

Cases:
  - no pause in 10 s of play with two pads streaming untouched
  - a pad goes silent while holding a button: paused within a second
  - a pad is removed: paused
  - a pad that isn't in any slot... can't exist (every pad gets one), so the
    third case is a pad going silent while the game is already paused:
    nothing happens

  ~/couchmix/venv/bin/python tests/pad_lost_pi_test.py
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))
import fake_pads  # noqa: E402
from rumble_pi_test import Sup  # noqa: E402

RT = os.environ.get("XDG_RUNTIME_DIR", "/tmp")


def events_since(t0, kind):
    out = []
    for line in open(os.path.expanduser("~/couchmix/results/events.jsonl")):
        r = json.loads(line)
        if r.get("t", 0) >= t0 and r.get("kind") == kind:
            out.append(r)
    return out


def main():
    pads = fake_pads.Client(os.path.join(RT, "couchmix-fakepads.sock"))
    sup = Sup()
    for pid in ("w1", "w2"):
        pads.call("remove", id=pid)
    pads.call("add", id="w1", kind="ds4", mac="aa:bb:cc:00:05:01")
    pads.call("add", id="w2", kind="ds5", mac="aa:bb:cc:00:05:02")
    time.sleep(2.0)  # numbered, and the launcher has seen them stream
    failures, results = [], {}

    def check(name, ok, **info):
        results[name] = info
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}: {info}")
        if not ok:
            failures.append(name)

    def start_game():
        sup.call("force_quit")
        sup.wait_state("idle")
        sup.call("reset_failures", cart="probe4.wasc")
        sup.call("launch", cart="probe4.wasc")
        return sup.wait_state("running")

    if not start_game():
        print("probe4 never ran")
        return 1
    t0 = time.monotonic()
    time.sleep(10)
    check("no false alarm in 10 s", not events_since(t0, "pad_lost") and
          sup.call("status")["state"] == "running")

    pads.call("hold", id="w2", button="east", down=True)
    time.sleep(0.3)
    t_silent = time.monotonic()
    pads.call("silent", id="w2", on=True)
    paused = sup.wait_state("paused", timeout=5)
    lost = events_since(t_silent, "pad_lost")
    pause = events_since(t_silent, "pause")
    check("silent pad pauses the game", paused and bool(lost),
          detect_ms=round((lost[0]["t"] - t_silent) * 1000) if lost else None,
          pause_ms=round((pause[0]["t"] - t_silent) * 1000) if pause else None,
          why=lost[0].get("why") if lost else None, slot=lost[0].get("slot") if lost else None)
    pads.call("silent", id="w2", on=False)
    pads.call("hold", id="w2", button="east", down=False)
    time.sleep(1.0)

    t_quiet = time.monotonic()
    pads.call("silent", id="w1", on=True)
    time.sleep(1.5)
    check("silence while already paused does nothing",
          sup.call("status")["state"] == "paused" and
          not [e for e in events_since(t_quiet, "pause")])
    pads.call("silent", id="w1", on=False)
    time.sleep(1.0)

    sup.call("resume")
    sup.wait_state("running")
    time.sleep(1.0)
    t_rm = time.monotonic()
    pads.call("remove", id="w1")
    paused = sup.wait_state("paused", timeout=5)
    lost = events_since(t_rm, "pad_lost")
    check("removed pad pauses the game", paused and bool(lost),
          detect_ms=round((lost[0]["t"] - t_rm) * 1000) if lost else None,
          why=lost[0].get("why") if lost else None)

    sup.call("quit")
    sup.wait_state("idle")
    pads.call("remove", id="w2")
    print(json.dumps(results))
    print("\nall checks passed" if not failures else f"\nFAILED: {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
