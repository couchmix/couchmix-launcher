#!/usr/bin/env python3
"""switch_rumble_pi_test.py: a held rumble reaches a Switch pad steadily (milestone 013).

Runs on the Pi with a fake Bluetooth Pro Controller (bench/fake_switch_pad.py)
going through the real hid-nintendo driver, its input reports paced the way
the 8BitDo's arrive (four every 40 ms) or the way a Nintendo pad sends them
(one every 15 ms). The fake records every packet the pad is sent.

For each pacing, on a fresh pad:
  input   couchmix-input rumbles the pad at full strength for 2 s (its
          rumble command), through its hidraw node: the path a game's
          rumble takes too since milestone 021 (the game's clone of the pad,
          then couchmix-input). The pad must get a rumble packet at least
          every 100 ms for the whole 2 s, at full strength, and a silent one
          within 200 ms of the end.
  kernel  a 3 s FF_RUMBLE effect played through evdev, as SDL asks for it:
          how many packets hid-nintendo lets through. Printed, not checked:
          it's the driver's behaviour.

With --real it uses the Switch pad that's connected (the 8BitDo) instead,
and judges by the pad's own accelerometer, which its motors shake: lying
still it reads a few tens of counts per 100 ms, rumbling thousands.
couchmix-input must keep it shaking for the whole 2 s; the kernel's path is
printed. The pad should lie still on a table.

  ~/couchmix/venv/bin/python tests/switch_rumble_pi_test.py [--pacing clumped|even|both] [--real]

couchmix-input opens the pad's hidraw node, which setup.sh's udev rule gives
the input group. The console must be idle (couchmix-input refuses a rumble
while a game has the pads).
"""

import argparse
import json
import os
import sys
import threading
import time
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))
from fake_switch_pad import FakeSwitchPad, amp_codes  # noqa: E402

HOLD_FROM, HOLD_TO = 30, 210  # frames: about 0.5 s to 3.5 s at 60 a second
MAX_GAP = 0.100               # the pad holds a packet ~150 ms (MILESTONE_013)
STOP_WITHIN = 0.200


# ── The cart: rumbles pads 0-3 at (1.0, 1.0) for 100 ms every frame from
#    frame HOLD_FROM to HOLD_TO, then stops asking.

# ── couchmix-input's path ──

RT = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
RUMBLE_S = 2.0  # couchmix-input's rumble command's longest


def input_rumble(key):
    """couchmix-input rumbles the pad keyed key at full strength for 2 s:
    (the reply, when it was asked)."""
    import socket
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(os.path.join(RT, "couchmix-input.sock"))
    f = s.makefile("r")
    t = time.monotonic()
    s.sendall((json.dumps({"cmd": "rumble", "key": key, "strength": 1.0, "ms": int(RUMBLE_S * 1000)}) + "\n").encode())
    while True:
        m = json.loads(f.readline())
        if m.get("reply_to") == "rumble":
            s.close()
            return m, t


def rumble_path(key, since):
    """How couchmix-input drove key's motors, from its log: hidraw or sdl."""
    path = None
    try:
        for line in open(os.path.expanduser("~/couchmix/results/input.jsonl")):
            r = json.loads(line)
            if r.get("kind") == "rumble_path" and r.get("key") == key and r.get("t", 0) >= since - 60:
                path = r.get("path")
    except OSError:
        pass
    return path


def run_input(pad, failures, label):
    key = pad.uniq  # couchmix-input keys a pad by its uniq
    reply, t_start = input_rumble(key)
    print(f"  input: rumble {reply}")
    if not reply.get("ok"):
        failures.append(f"{label}: couchmix-input refused the rumble: {reply}")
        return
    time.sleep(RUMBLE_S + 1.0)
    via = rumble_path(key, t_start)
    print(f"  input: through {via}")
    if via != "hidraw":
        failures.append(f"{label}: couchmix-input rumbled the pad through {via}, not its hidraw node")
    rep = [(t, rid, r) for t, rid, r, _ in pad.out if t >= t_start]
    loud = [(t, rid, r) for t, rid, r in rep if amp_codes(r[:4]) != (0, 0) or amp_codes(r[4:]) != (0, 0)]
    if not loud:
        failures.append(f"{label}: no rumble reached the pad")
        return
    span = loud[-1][0] - loud[0][0]
    gaps = [b[0] - a[0] for a, b in zip(loud, loud[1:])]
    strengths = sorted({(amp_codes(r[:4]), amp_codes(r[4:])) for _, _, r in loud})
    silent_after = [t for t, rid, r in rep if t > loud[-1][0]
                    and amp_codes(r[:4]) == (0, 0) and amp_codes(r[4:]) == (0, 0)]
    print(f"  input: {len(loud)} rumble packets over {span:.2f} s "
          f"({len(loud) / max(span, 1e-3):.1f}/s), ids {sorted({rid for _, rid, _ in loud})}, "
          f"longest gap {max(gaps, default=0) * 1000:.0f} ms, strengths {strengths}")
    if span < RUMBLE_S - 0.3:
        failures.append(f"{label}: rumble lasted {span:.2f} s of the {RUMBLE_S:.0f} asked for")
    if gaps and max(gaps) > MAX_GAP:
        failures.append(f"{label}: {max(gaps) * 1000:.0f} ms between rumble packets")
    if strengths != [((100, 100), (100, 100))]:
        failures.append(f"{label}: strengths {strengths}, want full on both motors")
    if not silent_after:
        failures.append(f"{label}: no silent packet after the rumble")
    else:
        stop = silent_after[0] - loud[-1][0]
        print(f"  input: silent {stop * 1000:.0f} ms after the last rumble packet")
        if stop > STOP_WITHIN:
            failures.append(f"{label}: stopped {stop * 1000:.0f} ms after the last packet")


# ── The kernel's path ──

def run_kernel(pad):
    from evdev import InputDevice, ecodes, ff
    dev = InputDevice(pad.evdev())
    effect = ff.Effect(ecodes.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(3000, 0),
                       ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=0xFFFF,
                                                                weak_magnitude=0xFFFF)))
    eid = dev.upload_effect(effect)
    t0 = time.monotonic()
    dev.write(ecodes.EV_FF, eid, 1)
    time.sleep(3.5)
    dev.erase_effect(eid)
    dev.close()
    loud = pad.rumble_reports(since=t0, until=t0 + 3.5)
    when = ", ".join(f"{t - t0:.2f}" for t, _, _ in loud[:8])
    print(f"  kernel: {len(loud)} rumble packets in the 3.5 s after a 3 s effect"
          + (f", at {when} s" if loud else ""))
    return len(loud)


# ── A real pad, judged by its accelerometer ──

SHAKING = 300  # accelerometer range (3 axes summed) per window; still is ~30


class Motion:
    """The pad's accelerometer range in 100 ms windows, on a thread."""

    def __init__(self, node):
        from evdev import InputDevice
        self.dev = InputDevice(node)
        self.windows = []  # (monotonic start, range)
        self._run = True
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        import select
        from evdev import ecodes
        cur, lo, hi = {}, {}, {}
        start = time.monotonic()
        while self._run:
            now = time.monotonic()
            if now - start >= 0.1:
                self.windows.append((start, sum(hi[a] - lo[a] for a in hi)))
                start += 0.1
                lo, hi = dict(cur), dict(cur)
            if not select.select([self.dev.fd], [], [], 0.01)[0]:
                continue
            for ev in self.dev.read():
                if ev.type == ecodes.EV_ABS and ev.code in (0, 1, 2):
                    cur[ev.code] = ev.value
                    lo[ev.code] = min(lo.get(ev.code, ev.value), ev.value)
                    hi[ev.code] = max(hi.get(ev.code, ev.value), ev.value)

    def stop(self):
        self._run = False
        self._t.join(1)
        self.dev.close()

    def report(self, label, since, until):
        w = [(t, m) for t, m in self.windows if since <= t < until]
        on = [m >= SHAKING for _, m in w]
        if True in on:
            first = on.index(True)
            last = len(on) - 1 - on[::-1].index(True)
            held = on[first:last + 1]
            quiet = max((len(x) for x in "".join("1" if o else "0" for o in held).split("1")), default=0)
            print(f"  {label}: shaking {sum(on) * 0.1:.1f} s of {len(w) * 0.1:.1f}, "
                  f"from {w[first][0] - since:.1f} to {w[last][0] - since + 0.1:.1f} s, "
                  f"longest still stretch inside {quiet * 0.1:.1f} s; "
                  f"median {sorted(m for _, m in w)[len(w) // 2]}")
            return sum(on) * 0.1, quiet * 0.1
        print(f"  {label}: never shook (max {max((m for _, m in w), default=0)})")
        return 0.0, None


def real_pad(fakes=False):
    """(uniq, input node, motion node) of a connected Switch pad that isn't a
    fake (or is, to check this test)."""
    by_uniq = {}
    for n in sorted(os.listdir("/sys/class/input")):
        if not n.startswith("event"):
            continue
        base = f"/sys/class/input/{n}/device"
        try:
            uniq = open(f"{base}/uniq").read().strip().lower()
            nm = open(f"{base}/name").read().strip()
            ids = open(f"{base}/id/vendor").read().strip()
        except OSError:
            continue
        if ids == "057e" and uniq and (fakes or not uniq.startswith("fa:ce:")):
            by_uniq.setdefault(uniq, {})[nm.endswith("(IMU)")] = f"/dev/input/{n}"
    for uniq, d in by_uniq.items():
        if False in d and True in d:
            return uniq, d[False], d[True]
    return None


def run_real(failures, fakes=False):
    found = real_pad(fakes)
    if not found:
        failures.append("no Switch pad connected (wake it, then run this again)")
        return
    uniq, node, imu = found
    print(f"== the real pad {uniq} ({node}, motion {imu})")
    motion = Motion(imu)
    try:
        time.sleep(1.0)
        reply, t0 = input_rumble(uniq)
        print(f"  input: rumble {reply}, through {rumble_path(uniq, t0)}")
        time.sleep(RUMBLE_S + 1.0)
        shook, quiet = motion.report("input", t0, t0 + RUMBLE_S + 1.0)
        if shook < RUMBLE_S - 0.5:
            failures.append(f"input: the pad shook {shook:.1f} s of the {RUMBLE_S:.0f} asked for")
        if quiet is not None and quiet > 0.2:
            failures.append(f"input: the pad went still for {quiet:.1f} s mid-rumble")
        time.sleep(1.0)
        from evdev import InputDevice, ecodes, ff
        dev = InputDevice(node)
        eff = ff.Effect(ecodes.FF_RUMBLE, -1, 0, ff.Trigger(0, 0), ff.Replay(3000, 0),
                        ff.EffectType(ff_rumble_effect=ff.Rumble(strong_magnitude=0xFFFF,
                                                                 weak_magnitude=0xFFFF)))
        eid = dev.upload_effect(eff)
        t0 = time.monotonic()
        dev.write(ecodes.EV_FF, eid, 1)
        time.sleep(3.5)
        dev.erase_effect(eid)
        dev.close()
        motion.report("kernel", t0, t0 + 3.5)
    finally:
        motion.stop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pacing", choices=("clumped", "even", "both"), default="both")
    ap.add_argument("--real", action="store_true", help="the connected Switch pad, not a fake")
    ap.add_argument("--real-check", action="store_true",
                    help="--real's accelerometer judgement, on a fake pad that shakes while rumbled")
    a = ap.parse_args()
    failures = []
    pacings = ("clumped", "even") if a.pacing == "both" else (a.pacing,)
    if a.real:
        run_real(failures)
        pacings = ()
    elif a.real_check:
        pad = FakeSwitchPad("fa:ce:00:00:20:0c", "clumped").up()
        try:
            if pad.wait_ready():
                run_real(failures, fakes=True)
            else:
                failures.append("the fake pad didn't come up")
        finally:
            pad.down()
        pacings = ()
    for i, pacing in enumerate(pacings):
        print(f"== {pacing} input reports")
        pad = FakeSwitchPad(f"fa:ce:00:00:20:{i:02x}", pacing).up()
        try:
            if not pad.wait_ready():
                failures.append(f"{pacing}: hid-nintendo didn't set the fake pad up "
                                f"(subcommands {pad.subcmds})")
                continue
            time.sleep(1.0)  # let couchmix-input and the launcher settle on it
            run_input(pad, failures, pacing)
            run_kernel(pad)
        finally:
            pad.down()
        time.sleep(1.0)
    if failures:
        for f in failures:
            print(f"  FAIL  {f}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
