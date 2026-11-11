#!/usr/bin/env python3
"""pad_test_rumble_pi_test.py: the controller test's triggers rumble a Switch
pad through its hidraw node (milestone 018).

Runs on the Pi against the running couchmix-input, with a fake Bluetooth Pro
Controller (bench/fake_switch_pad.py) that the real hid-nintendo drives,
its input reports paced as the 8BitDo's arrive (four every 40 ms). As the
launcher's test screen does, it asks couchmix-input to test the pad
(test_pad), then holds ZL, lets go, holds ZR, lets go, and stops the test.
The fake records every packet it's sent:
  - ZL held: rumble packets at least every 100 ms, the left motor at full
    and the right one silent; ZR, the other way round;
  - each let go: a silent packet within 200 ms, and nothing after;
  - the test stopped: nothing more.
Through the kernel (hid-nintendo's rate limiter) the pad got a packet about
every 5 s (milestone 013), so a pass means the hidraw path.

  ~/couchmix/venv/bin/python tests/pad_test_rumble_pi_test.py
"""

import json
import os
import socket
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))
from fake_switch_pad import FakeSwitchPad, amp_codes, is_silent  # noqa: E402

MAX_GAP = 0.100
STOP_WITHIN = 0.200
SOCK = os.path.join(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"), "couchmix-input.sock")


class Input:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)
        self.s.settimeout(0.1)
        self.buf = b""
        self.msgs = []

    def read(self):
        try:
            data = self.s.recv(65536)
        except socket.timeout:
            return
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.msgs.append(json.loads(line))

    def send(self, **msg):
        self.s.sendall((json.dumps(msg) + "\n").encode())

    def until(self, pred, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.read()
            for m in self.msgs:
                if pred(m):
                    return m
        return None


def motors(r):
    """(left, right): each motor's strongest band's amplitude code."""
    return max(amp_codes(r[:4])), max(amp_codes(r[4:]))


# The fake's button bits that SDL, through hid-nintendo and the runner's
# mapping file, reports as its left and right triggers (measured on the Pi:
# the fake's bytes don't land where a real Pro Controller's would, so these
# aren't its ZL and ZR bits). What matters is that couchmix-input sees lt
# and rt, as the test screen shows them.
TRIGGER_BITS = {"zl": (0, 0x40), "zr": (2, 0x80)}


def hold(pad, which, seconds):
    i, bit = TRIGGER_BITS[which]
    t0 = time.monotonic()
    pad.buttons[i] |= bit
    time.sleep(seconds)
    t1 = time.monotonic()
    pad.buttons[i] &= ~bit
    time.sleep(0.5)
    return t0, t1


def judge(pad, which, t0, t1):
    reps = [(t, r) for t, rid, r, _ in pad.out if t0 <= t <= t1 + 0.4]
    loud = [(t, r) for t, r in reps if not is_silent(r) and t <= t1 + 0.1]
    gaps = [b[0] - a[0] for a, b in zip(loud, loud[1:])]
    side = [motors(r) for _, r in loud]
    want = (lambda m: m[0] >= 90 and m[1] == 0) if which == "zl" else (lambda m: m[1] >= 90 and m[0] == 0)
    silent = [t for t, r in reps if is_silent(r) and t > t1]
    after = [t for t, r in reps if not is_silent(r) and t > t1 + STOP_WITHIN]
    out = {"packets": len(loud), "first_after_s": round(loud[0][0] - t0, 3) if loud else None,
           "longest_gap_s": round(max(gaps), 3) if gaps else None,
           "right_motor": all(want(m) for m in side) if side else False,
           "silent_after_s": round(silent[0] - t1, 3) if silent else None, "loud_after": len(after)}
    out["ok"] = bool(loud and out["first_after_s"] < 0.2 and (not gaps or max(gaps) <= MAX_GAP)
                     and out["right_motor"] and silent and silent[0] - t1 <= STOP_WITHIN and not after)
    return out


def main():
    inp = Input(SOCK)
    pad = FakeSwitchPad(pacing="clumped").up()
    res = {}
    try:
        if not pad.wait_ready():
            sys.exit("hid-nintendo didn't set the fake pad up")
        key = pad.uniq
        listed = inp.until(lambda m: m.get("event") == "pads" and any(p["key"] == key for p in m["pads"]), 10)
        if not listed:
            sys.exit(f"couchmix-input didn't list the fake pad ({key})")
        inp.send(cmd="test_pad", key=key)
        if not inp.until(lambda m: m.get("reply_to") == "test_pad" and m.get("ok"), 3):
            sys.exit("test_pad refused")
        time.sleep(0.5)
        before = len(pad.out)
        for which in ("zl", "zr"):
            t0, t1 = hold(pad, which, 1.5)
            res[which] = judge(pad, which, t0, t1)
        inp.send(cmd="test_pad", key=None)
        time.sleep(0.5)
        n = len(pad.out)
        i, bit = TRIGGER_BITS["zl"]
        pad.buttons[i] |= bit
        time.sleep(0.6)
        pad.buttons[i] &= ~bit
        res["after_the_test"] = {"loud": len([1 for _, _, r, _ in pad.out[n:] if not is_silent(r)])}
        res["packets_in_all"] = len(pad.out) - before
    finally:
        pad.down()
    ok = res["zl"]["ok"] and res["zr"]["ok"] and res["after_the_test"]["loud"] == 0
    print(json.dumps({"ok": ok, **res}, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
