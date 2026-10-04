#!/usr/bin/env python3
"""slots_more_pi_test.py: the harder player-slot cases (milestone 002, tasks 5 and 10).

Runs on the Pi against the live services with fake Bluetooth pads
(fake_pads.py) and a uinput pad that has no Home button.

  - the launcher is killed mid-game and restarted: it takes the slots back
    from the supervisor, and the library keeps the game's numbering
  - a pad connects while a slow cart is still loading (the table has
    already gone to the runner): the runner gives it a slot the launcher's
    table didn't use. No v4 game loads slowly enough (the slowest Defold
    example has its first frame in under a second in the sim), so this is
    the bench's slow cart, which counts in wc_init.
  - a pad with no Home button opens the Home menu with Start held 2 s, and a
    short Start press doesn't

  ~/couchmix/venv/bin/python tests/slots_more_pi_test.py
"""

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))
import fake_pads  # noqa: E402
from couchmix_bench import slow_cart  # noqa: E402
from pad_lost_pi_test import events_since  # noqa: E402
from rumble_pi_test import Sup  # noqa: E402

RT = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
CARTS = os.path.expanduser("~/couchmix/carts")
SLOW = "zz-slow.wasc"  # 1.5e9 in wc_init: 3 s in the Docker sim, longer on the Pi


def generic_pad():
    """A pad SDL has no mapping for, without BTN_MODE: no Home button."""
    from evdev import AbsInfo, UInput, ecodes as e
    stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
    hat = AbsInfo(0, -1, 1, 0, 0, 0)
    caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_NORTH, e.BTN_WEST, e.BTN_TL, e.BTN_TR,
                       e.BTN_SELECT, e.BTN_START],
            e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)]}
    return UInput(caps, name="Couchmix Test Pad Without Home", vendor=0x1209, product=0x0001,
                  version=0x0100, bustype=e.BUS_USB, phys="slots-test/nohome")


def main():
    pads = fake_pads.Client(os.path.join(RT, "couchmix-fakepads.sock"))
    sup = Sup()
    failures, results = [], {}

    def check(name, ok, **info):
        results[name] = info
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}: {info}")
        if not ok:
            failures.append(name)

    def slots():
        return {v["key"]: int(k) for k, v in (sup.call("status").get("slots") or {}).items()}

    sup.call("force_quit")
    sup.wait_state("idle")
    for pid in ("s1", "s2", "s3"):
        pads.call("remove", id=pid)
    time.sleep(1.0)
    pads.call("add", id="s1", kind="ds5", mac="aa:bb:cc:00:06:01")
    time.sleep(0.5)
    pads.call("add", id="s2", kind="ds4", mac="aa:bb:cc:00:06:02")
    time.sleep(1.5)
    lib = slots()
    a, b = "aa:bb:cc:00:06:01", "aa:bb:cc:00:06:02"

    # ── launcher restart mid-game ──
    sup.call("reset_failures", cart="probe4.wasc")
    sup.call("launch", cart="probe4.wasc")
    sup.wait_state("running")
    time.sleep(1.0)
    subprocess.run(["systemctl", "--user", "kill", "-s", "KILL", "couchmix-launcher"], check=False)
    time.sleep(4.0)  # systemd restarts it
    st = sup.call("status")
    pads.call("remove", id="s2")
    time.sleep(1.0)
    pads.call("add", id="s2", kind="ds4", mac=b)
    time.sleep(1.5)
    sup.call("quit")
    sup.wait_state("idle")
    time.sleep(1.5)
    after = slots()
    check("launcher restart keeps the numbering",
          st["state"] == "running" and after.get(a) == lib.get(a) and after.get(b) == lib.get(b),
          before=lib, after=after, state_after_restart=st["state"])

    # ── a pad joins while a slow cart loads ──
    with open(os.path.join(CARTS, SLOW), "wb") as f:
        f.write(slow_cart(1_500_000_000))
    sup.call("reset_failures", cart=SLOW)
    t0 = time.monotonic()
    sup.call("launch", cart=SLOW)
    time.sleep(2.0)  # loading: no first frame yet
    loading = sup.call("status")["state"]
    pads.call("add", id="s3", kind="ds5", mac="aa:bb:cc:00:06:03")
    sup.wait_state("running", timeout=40)
    time.sleep(1.5)
    game = {e["key"]: e["slot"] for e in events_since(t0, "slot") if e["connected"]}
    c = "aa:bb:cc:00:06:03"
    check("pad joining during the load gets its own slot",
          loading == "launching" and game.get(c) is not None and
          game.get(c) not in (game.get(a), game.get(b)) and game.get(a) == lib.get(a),
          state_when_added=loading, game=game)
    sup.call("quit")
    sup.wait_state("idle", timeout=15)
    os.remove(os.path.join(CARTS, SLOW))
    time.sleep(1.0)

    # ── Home on a pad with no Home button ──
    from evdev import ecodes as e
    pad = generic_pad()
    time.sleep(2.0)
    sup.call("reset_failures", cart="probe4.wasc")
    sup.call("launch", cart="probe4.wasc")
    sup.wait_state("running")
    time.sleep(1.0)
    pad.write(e.EV_KEY, e.BTN_START, 1); pad.syn()
    time.sleep(0.5)
    pad.write(e.EV_KEY, e.BTN_START, 0); pad.syn()
    time.sleep(1.0)
    short_ok = sup.call("status")["state"] == "running"
    t_down = time.monotonic()
    pad.write(e.EV_KEY, e.BTN_START, 1); pad.syn()
    paused = sup.wait_state("paused", timeout=4)
    t_paused = time.monotonic()
    pad.write(e.EV_KEY, e.BTN_START, 0); pad.syn()
    check("Start held 2 s opens Home on a pad without one; a tap doesn't",
          short_ok and paused, tap_kept_running=short_ok,
          hold_to_pause_s=round(t_paused - t_down, 2) if paused else None)
    pad.close()
    sup.call("force_quit")
    sup.wait_state("idle")
    for pid in ("s1", "s2", "s3"):
        pads.call("remove", id=pid)

    print(json.dumps(results))
    print("\nall checks passed" if not failures else f"\nFAILED: {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
