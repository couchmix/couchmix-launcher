#!/usr/bin/env python3
"""switch_rumble_pi_test.py: a held rumble reaches a Switch pad steadily (milestone 013).

Runs on the Pi with a fake Bluetooth Pro Controller (bench/fake_switch_pad.py)
going through the real hid-nintendo driver, its input reports paced the way
the 8BitDo's arrive (four every 40 ms) or the way a Nintendo pad sends them
(one every 15 ms). The fake records every packet the pad is sent.

For each pacing, on a fresh pad:
  runner  wasmcart-run with a cart that rumbles every pad at full strength
          for 3 s on its own. The pad must get a rumble packet at least every
          100 ms for the whole 3 s, at full strength, and a silent one within
          200 ms of the cart's rumble running out.
  kernel  a 3 s FF_RUMBLE effect played through evdev, as SDL (and the runner
          before milestone 013) asks for it: how many packets hid-nintendo
          lets through. Printed, not checked: it's the driver's behaviour.

With --real it uses the Switch pad that's connected (the 8BitDo) instead,
and judges by the pad's own accelerometer, which its motors shake: lying
still it reads a few tens of counts per 100 ms, rumbling thousands. The runner
must keep it shaking for the whole 3 s; the kernel's path is printed. The pad
should lie still on a table.

  ~/couchmix/venv/bin/python tests/switch_rumble_pi_test.py \\
      [--runner ~/couchmix/bin/wasmcart-run] [--pacing clumped|even|both] [--real]

The runner opens the pad's hidraw node, which setup.sh's udev rule gives the
input group; run with sudo where the rule isn't installed. Other pads that are
connected rumble too.
"""

import argparse
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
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

def leb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def sleb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if (n == 0 and not b & 0x40) or (n == -1 and b & 0x40):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def section(sid, body):
    return bytes([sid]) + leb(len(body)) + body


def vec(items):
    return leb(len(items)) + b"".join(items)


def name(s):
    return leb(len(s)) + s.encode()


def i32(n):
    return b"\x41" + sleb(n)


def f32(x):
    return b"\x43" + struct.pack("<f", x)


def rumble_cart():
    info_at, fb_at, input_at, state_at = 1024, 2048, 4096, 8192
    info = struct.pack("<18I", 4, 8, 8, fb_at, 0, 0, 0, input_at, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    types = vec([b"\x60\x00\x01\x7f",                  # () -> i32
                 b"\x60\x00\x00",                      # () -> ()
                 b"\x60\x04\x7f\x7d\x7d\x7f\x00"])     # wc_pad_rumble(i32, f32, f32, i32)
    imports = vec([name("env") + name("wc_pad_rumble") + b"\x00" + leb(2)])
    funcs = vec([leb(0), leb(1)])                      # functions 1 and 2
    mem = vec([b"\x00" + leb(1)])
    exports = vec([name("memory") + b"\x02" + leb(0), name("wc_get_info") + b"\x00" + leb(1),
                   name("wc_render") + b"\x00" + leb(2)])
    frame = i32(state_at) + b"\x28\x02\x00"           # i32.load
    render = (
        i32(state_at) + frame + i32(1) + b"\x6a" + b"\x36\x02\x00"   # frame += 1
        + frame + i32(HOLD_FROM) + b"\x4e"                          # frame >= FROM
        + frame + i32(HOLD_TO) + b"\x48"                            # frame < TO
        + b"\x71" + b"\x04\x40"                                     # and; if
        + b"".join(i32(p) + f32(1.0) + f32(1.0) + i32(100) + b"\x10\x00" for p in range(4))
        + b"\x0b"
    )

    def body(code):
        b = b"\x00" + code + b"\x0b"
        return leb(len(b)) + b

    code = vec([body(i32(info_at)), body(render)])
    data = vec([b"\x00" + i32(info_at) + b"\x0b" + leb(len(info)) + info])
    wasm = (b"\x00asm\x01\x00\x00\x00" + section(1, types) + section(2, imports) +
            section(3, funcs) + section(5, mem) + section(7, exports) + section(10, code) +
            section(11, data))
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("manifest.json", json.dumps({"name": "switchrumble", "abi": 4}))
        f.writestr("cart.wasm", wasm)
    return z.getvalue()


# ── The runner's path ──

def run_runner(runner, pad, failures, label):
    hidraw = None
    try:
        hidraw = "/dev/" + os.listdir(f"/sys/class/input/{os.path.basename(pad.evdev())}"
                                      "/device/device/hidraw")[0]
    except (OSError, IndexError, TypeError):
        pass
    with tempfile.TemporaryDirectory() as d:
        cart = os.path.join(d, "switchrumble.wasc")
        open(cart, "wb").write(rumble_cart())
        env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy",
                   SDL_JOYSTICK_HIDAPI="0")  # as the supervisor runs games
        t_start = time.monotonic()
        proc = subprocess.Popen([runner, cart], env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True)
        err = []
        threading.Thread(target=lambda: err.extend(l.rstrip() for l in proc.stderr),
                         daemon=True).start()
        time.sleep(5.0)
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    via = [l for l in err if "rumbles through" in l or "can't open" in l]
    print(f"  runner: {'; '.join(via) or 'no hidraw line'}")
    if not any(hidraw and l.endswith(hidraw) for l in via):
        failures.append(f"{label}: the runner didn't rumble the pad through {hidraw}")
    rep = [(t, rid, r) for t, rid, r, _ in pad.out if t >= t_start]
    loud = [(t, rid, r) for t, rid, r in rep if amp_codes(r[:4]) != (0, 0) or amp_codes(r[4:]) != (0, 0)]
    if not loud:
        failures.append(f"{label}: no rumble reached the pad")
        print("  runner output:\n    " + "\n    ".join(err[-12:]))
        return
    span = loud[-1][0] - loud[0][0]
    gaps = [b[0] - a[0] for a, b in zip(loud, loud[1:])]
    strengths = sorted({(amp_codes(r[:4]), amp_codes(r[4:])) for _, _, r in loud})
    silent_after = [t for t, rid, r in rep if t > loud[-1][0]
                    and amp_codes(r[:4]) == (0, 0) and amp_codes(r[4:]) == (0, 0)]
    print(f"  runner: {len(loud)} rumble packets over {span:.2f} s "
          f"({len(loud) / max(span, 1e-3):.1f}/s), ids {sorted({rid for _, rid, _ in loud})}, "
          f"longest gap {max(gaps, default=0) * 1000:.0f} ms, strengths {strengths}")
    if span < 2.5:
        failures.append(f"{label}: rumble lasted {span:.2f} s of the cart's 3")
    if gaps and max(gaps) > MAX_GAP:
        failures.append(f"{label}: {max(gaps) * 1000:.0f} ms between rumble packets")
    if strengths != [((100, 100), (100, 100))]:
        failures.append(f"{label}: strengths {strengths}, want full on both motors")
    if not silent_after:
        failures.append(f"{label}: no silent packet after the rumble")
    else:
        stop = silent_after[0] - loud[-1][0]
        print(f"  runner: silent {stop * 1000:.0f} ms after the last rumble packet")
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


def run_real(runner, failures, fakes=False):
    found = real_pad(fakes)
    if not found:
        failures.append("no Switch pad connected (wake it, then run this again)")
        return
    uniq, node, imu = found
    print(f"== the real pad {uniq} ({node}, motion {imu})")
    motion = Motion(imu)
    try:
        time.sleep(1.0)
        with tempfile.TemporaryDirectory() as d:
            cart = os.path.join(d, "switchrumble.wasc")
            open(cart, "wb").write(rumble_cart())
            env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy",
                       SDL_JOYSTICK_HIDAPI="0")
            t0 = time.monotonic()
            proc = subprocess.Popen([runner, cart], env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, text=True)
            err = []
            threading.Thread(target=lambda: err.extend(l.rstrip() for l in proc.stderr),
                             daemon=True).start()
            time.sleep(5.0)
            proc.terminate()
            proc.wait(timeout=10)
        print("  runner: " + "; ".join(l for l in err if "rumbles through" in l or "can't open" in l))
        shook, quiet = motion.report("runner", t0, t0 + 5.0)
        if shook < 2.5:
            failures.append(f"runner: the pad shook {shook:.1f} s of the cart's 3")
        if quiet is not None and quiet > 0.2:
            failures.append(f"runner: the pad went still for {quiet:.1f} s mid-rumble")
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
    ap.add_argument("--runner", default=os.path.expanduser("~/couchmix/bin/wasmcart-run"))
    ap.add_argument("--pacing", choices=("clumped", "even", "both"), default="both")
    ap.add_argument("--real", action="store_true", help="the connected Switch pad, not a fake")
    ap.add_argument("--real-check", action="store_true",
                    help="--real's accelerometer judgement, on a fake pad that shakes while rumbled")
    a = ap.parse_args()
    failures = []
    pacings = ("clumped", "even") if a.pacing == "both" else (a.pacing,)
    if a.real:
        run_real(a.runner, failures)
        pacings = ()
    elif a.real_check:
        pad = FakeSwitchPad("fa:ce:00:00:20:0c", "clumped").up()
        try:
            if pad.wait_ready():
                run_real(a.runner, failures, fakes=True)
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
            run_runner(a.runner, pad, failures, pacing)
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
