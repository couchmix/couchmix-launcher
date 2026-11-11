#!/usr/bin/env python3
"""rumble_pi_test.py: rumble starts and stops when it should (milestone 002, task 6).

Runs on the Pi against the live supervisor and launcher, with a fake
Bluetooth DualShock 4 from fake_pads.py going through the real hid-playstation
driver. The probe cart rumbles its pad (couchmix-input's clone of the fake
one, milestone 021) for as long as its A is held, and couchmix-input drives
the real pad's motors, so the fake pad's output reports show when the
motors start and stop.

Cases, each with A held on the pad:
  - release A                     the cart stops it
  - Home, cooperative pause       couchmix-input stops it as the game loses the pads
  - Home, SIGSTOP pause           the same (and the supervisor mutes FF_GAIN)
  - quit from the Home menu
  - SIGKILL of the game           the kernel erases its effect with its fd, and
                                  couchmix-input stops the motors (the game's own
                                  pid, from the supervisor's pidfile)

  ~/couchmix/venv/bin/python tests/rumble_pi_test.py
"""

import json
import os
import signal
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))
import fake_pads  # noqa: E402

RT = os.environ.get("XDG_RUNTIME_DIR", "/tmp")


class Sup:
    def __init__(self, path=None):
        """The supervisor's socket, or another service's in the same JSON lines."""
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path or os.path.join(RT, "couchmix.sock"))
        self.f = self.s.makefile("r")

    def call(self, cmd, **kw):
        self.s.sendall((json.dumps({"cmd": cmd, "t": time.monotonic(), **kw}) + "\n").encode())
        while True:
            msg = json.loads(self.f.readline())
            if msg.get("reply_to") == cmd:
                return msg

    def wait_state(self, want, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.call("status").get("state") == want:
                return True
            time.sleep(0.05)
        return False


def first_after(rumble, t0, pred):
    for t, strong, weak in rumble:
        if t >= t0 and pred(strong, weak):
            return t
    return None


def main():
    pads = fake_pads.Client(os.path.join(RT, "couchmix-fakepads.sock"))
    sup = Sup()
    pads.call("remove", id="r1")
    r = pads.call("add", id="r1", kind="ds4", mac="aa:bb:cc:00:01:01")
    if not r.get("ok"):
        print("could not add a fake pad:", r)
        return 1
    time.sleep(1.5)  # the launcher numbers it
    results, failures = {}, []

    def run_case(name, mode, action):
        sup.call("force_quit")
        sup.wait_state("idle")
        sup.call("set_pause_mode", mode=mode)
        sup.call("reset_failures", cart="probe4.cmx")  # the kill cases count as failures
        sup.call("launch", cart="probe4.cmx")
        if not sup.wait_state("running"):
            failures.append(f"{name}: probe4 never ran")
            return
        time.sleep(1.0)
        t_down = pads.call("hold", id="r1", button="south", down=True)["t"]
        time.sleep(0.6)
        t_act = time.monotonic()
        action()
        time.sleep(1.5)
        rumble = pads.call("rumble", id="r1")["rumble"]
        started = first_after(rumble, t_down, lambda s, w: s > 0 or w > 0)
        stopped = first_after(rumble, t_act, lambda s, w: s == 0 and w == 0)
        res = {"start_ms": round((started - t_down) * 1000, 1) if started else None,
               "stop_ms": round((stopped - t_act) * 1000, 1) if stopped else None}
        results[name] = res
        ok = res["start_ms"] is not None and res["stop_ms"] is not None and res["stop_ms"] < 500
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}: {res}")
        if not ok:
            failures.append(name)
        pads.call("hold", id="r1", button="south", down=False)
        time.sleep(0.3)

    def home():
        pads.call("press", id="r1", button="home", hold_ms=80)

    def kill_game():
        # The game itself, in its jail (milestone 021): the supervisor's
        # pidfile has it after bwrap's pid and the scope. Killing bwrap
        # would leave the game running.
        pid = None
        try:
            with open(os.path.join(RT, "couchmix-game.pid")) as f:
                pid = int(f.read().split()[2])
        except (OSError, ValueError, IndexError):
            pass
        if pid:
            os.kill(pid, signal.SIGKILL)

    run_case("release_a", "coop", lambda: pads.call("hold", id="r1", button="south", down=False))
    run_case("home_coop", "coop", home)
    run_case("home_sigstop", "sigstop", home)
    run_case("quit", "coop", lambda: sup.call("quit"))
    run_case("sigkill", "coop", kill_game)

    sup.call("force_quit")
    sup.wait_state("idle")
    sup.call("set_pause_mode", mode="coop")
    pads.call("remove", id="r1")
    print(json.dumps(results))
    print("\nall checks passed" if not failures else f"\nFAILED: {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
