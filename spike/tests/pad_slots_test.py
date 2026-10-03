#!/usr/bin/env python3
"""pad_slots_test.py: the couchmix runner keeps each controller in its slot.

Drives the runner directly, without the supervisor or labwc, using uinput
pads that each have their own `phys` (their key, since uinput can't set
`uniq`) and the probe carts, which log every button edge with its pad.

Checks:
  - seeded slots: COUCHMIX_PAD_SLOTS puts pad b in slot 0 though a came first
  - each pad's presses land in its own slot (probe4 declares 4 players)
  - slot changes arrive on the heartbeat fd as "L" lines
  - a pad that leaves keeps its slot; a new pad skips it; the old pad gets
    it back
  - a 1-player cart (probe) hears every pad on slot 0
  - one physical pad takes one slot

Linux only: needs /dev/uinput, python3-evdev, and SDL able to see new
/dev/input nodes (the Docker sim: --device /dev/uinput
--device-cgroup-rule='c 13:* rmw' -v /dev/input:/dev/input).

  python3 tests/pad_slots_test.py <wasmcart-run> <carts dir>
"""

import os
import re
import subprocess
import sys
import threading
import time

from evdev import AbsInfo, UInput, ecodes as e

EDGE = re.compile(r"probe: edge pad=(\d+) .*buttons=0x([0-9a-f]+)")
PREFIX = "slot-test/"


class Pad:
    def __init__(self, name):
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        trig = AbsInfo(0, 0, 255, 0, 0, 0)
        hat = AbsInfo(0, -1, 1, 0, 0, 0)
        caps = {
            e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y, e.BTN_TL, e.BTN_TR, e.BTN_SELECT,
                       e.BTN_START, e.BTN_MODE, e.BTN_THUMBL, e.BTN_THUMBR],
            e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_Z, trig), (e.ABS_RX, stick),
                       (e.ABS_RY, stick), (e.ABS_RZ, trig), (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)],
        }
        self.key = PREFIX + name
        self.ui = UInput(caps, name="Microsoft X-Box 360 pad", vendor=0x045E, product=0x028E,
                         version=0x110, bustype=e.BUS_USB, phys=self.key)

    def tap(self, code=e.BTN_A):
        self.ui.write(e.EV_KEY, code, 1)
        self.ui.syn()
        time.sleep(0.1)
        self.ui.write(e.EV_KEY, code, 0)
        self.ui.syn()
        time.sleep(0.1)

    def close(self):
        self.ui.close()


class Runner:
    def __init__(self, binary, cart, seed=""):
        r, w = os.pipe()
        env = dict(os.environ)
        env.setdefault("SDL_VIDEODRIVER", "offscreen")
        env.setdefault("SDL_RENDER_DRIVER", "software")
        env.setdefault("SDL_AUDIODRIVER", "dummy")
        if not os.path.exists("/run/udev/control"):
            env.setdefault("SDL_JOYSTICK_DISABLE_UDEV", "1")
        env["COUCHMIX_HEARTBEAT_FD"] = str(w)
        env["COUCHMIX_PAD_SLOTS"] = seed
        self.proc = subprocess.Popen([binary, cart], env=env, pass_fds=(w,),
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        os.close(w)
        self.edges, self.slots, self.log = [], [], []
        self.lock = threading.Lock()
        threading.Thread(target=self._stderr, daemon=True).start()
        threading.Thread(target=self._hb, args=(os.fdopen(r, "r"),), daemon=True).start()

    def _stderr(self):
        for line in self.proc.stderr:
            self.log.append(line.rstrip())
            m = EDGE.search(line)
            if m and int(m.group(2), 16):  # presses, not releases
                with self.lock:
                    self.edges.append(int(m.group(1)))

    def _hb(self, f):
        for line in f:
            p = line.split()
            if p and p[0] == "L" and len(p) == 5 and p[4].startswith(PREFIX):
                with self.lock:
                    self.slots.append((int(p[1]), int(p[3]), p[4][len(PREFIX):]))

    def take(self, settle=2.0):
        time.sleep(settle)
        with self.lock:
            edges, slots = self.edges, self.slots
            self.edges, self.slots = [], []
        return edges, slots

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()


failures = []


def expect(what, got, want):
    ok = got == want
    print(f"  {'ok  ' if ok else 'FAIL'}  {what}: {got}" + ("" if ok else f", want {want}"))
    if not ok:
        failures.append(what)


def main():
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    binary, carts = sys.argv[1], sys.argv[2]

    print("probe4, 4 players, b seeded into slot 0")
    a = Pad("a")
    time.sleep(0.3)
    b = Pad("b")
    time.sleep(1.0)
    r = Runner(binary, os.path.join(carts, "probe4.wasc"), seed=f"0={PREFIX}b")
    try:
        _, slots = r.take(4.0)
        expect("startup slots", sorted(slots), [(0, 1, "b"), (1, 1, "a")])
        a.tap()
        b.tap()
        edges, _ = r.take(1.0)
        expect("a's press on slot 1, b's on 0", edges, [1, 0])
        b.close()
        _, slots = r.take()
        expect("b leaves, slot 0 reads disconnected", slots, [(0, 0, "b")])
        c = Pad("c")
        _, slots = r.take()
        expect("new pad c skips b's held slot", slots, [(2, 1, "c")])
        b = Pad("b")
        _, slots = r.take()
        expect("b comes back to slot 0", slots, [(0, 1, "b")])
        b.tap()
        c.tap()
        edges, _ = r.take(1.0)
        expect("b on slot 0, c on slot 2", edges, [0, 2])
        c.close()
    finally:
        r.stop()

    print("probe, 1 player: every pad drives slot 0")
    r = Runner(binary, os.path.join(carts, "probe.wasc"))
    try:
        _, slots = r.take(4.0)
        expect("one slot per pad", sorted(s[0] for s in slots), [0, 1])
        a.tap()
        time.sleep(0.2)
        b.tap()
        edges, _ = r.take(1.0)
        expect("both presses on slot 0", edges, [0, 0])
    finally:
        r.stop()
        a.close()
        b.close()

    if failures and r.log:
        print("runner output (last run):\n  " + "\n  ".join(r.log[-15:]))
    print("\nall checks passed" if not failures else f"\nFAILED: {', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
