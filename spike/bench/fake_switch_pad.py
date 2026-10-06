#!/usr/bin/env python3
"""fake_switch_pad.py: a Bluetooth Switch Pro Controller made of uhid, for tests on the Pi.

The real hid-nintendo driver binds to it: the fake answers the driver's
setup (device info, calibration reads from SPI flash, report mode, IMU and
vibration on, player LEDs) and then streams full input reports (0x30). It
records every output report the pad is sent, by the driver or by anything
writing its hidraw node: report 0x10 (rumble only) and 0x01 (rumble plus a
subcommand). Its accelerometer shakes while it's being sent a rumble.

The pacing of the input reports is what hid-nintendo's rate limiter looks
at before each rumble packet:
  even     one every 15 ms, as a Nintendo pad sends them
  clumped  four back to back every 40 ms, as the 8BitDo's arrive on the Pi
           (MILESTONE_013, measured with btmon)

  fake_switch_pad.py [--pacing even|clumped] [--seconds N]
      bring one up, print its nodes and what it's sent, and remove it

As a module: FakeSwitchPad(...).up() runs it on a thread; .down() removes
it. Needs read/write on /dev/uhid (spike/pi/setup.sh) and hid-tools
(~/couchmix/venv).
"""

import argparse
import os
import struct
import threading
import time

from hidtools.uhid import UHIDDevice

BUS_BLUETOOTH = 0x05

# Vendor-defined reports with the Pro Controller's ids. hid-nintendo reads
# the raw bytes and makes its own input devices, so only the ids and rough
# sizes matter: inputs 0x21 (subcommand reply), 0x30 (full report) and 0x3F
# (simple report), outputs 0x01 (rumble and subcommand) and 0x10 (rumble).
def _report(rid, usage, count, main):
    return [0x85, rid, 0x09, usage, 0x75, 0x08, 0x95, count, main, 0x02]

RDESC = bytes(
    [0x05, 0x01, 0x09, 0x05, 0xA1, 0x01,          # Generic Desktop, Game Pad
     0x06, 0x01, 0xFF, 0x15, 0x00, 0x26, 0xFF, 0x00]  # vendor page, 0..255
    + _report(0x21, 0x21, 48, 0x81)
    + _report(0x30, 0x30, 48, 0x81)
    + _report(0x3F, 0x3F, 11, 0x81)
    + _report(0x01, 0x01, 48, 0x91)
    + _report(0x10, 0x10, 9, 0x91)
    + [0xC0])

SILENT = bytes.fromhex("0001404000014040")


def _pack12(a, b):
    return bytes([a & 0xFF, ((a >> 8) & 0x0F) | ((b & 0x0F) << 4), (b >> 4) & 0xFF])


# The SPI flash the driver reads: no user calibration (no magic), and
# plausible factory calibration for both sticks and the IMU.
FLASH = {
    0x8010: b"\xff\xff", 0x801B: b"\xff\xff", 0x8026: b"\xff\xff",
    0x603D: _pack12(0x600, 0x600) + _pack12(0x800, 0x800) + _pack12(0x600, 0x600),
    0x6046: _pack12(0x800, 0x800) + _pack12(0x600, 0x600) + _pack12(0x600, 0x600),
    0x6020: struct.pack("<12h", 0, 0, 0, 0x4000, 0x4000, 0x4000, 0, 0, 0, 0x343B, 0x343B, 0x343B),
}


def amp_codes(motor):
    """One motor's 4 rumble bytes -> (high band, low band) amplitude codes,
    0 (silent) to 100 (full)."""
    hf = (motor[1] & 0xFE) >> 1
    lf = max(0, (motor[3] - 0x40) * 2 + (motor[2] >> 7)) if motor[3] >= 0x40 else 0
    return hf, lf


def is_silent(rumble):
    """Both motors off. hid-nintendo's rumble bytes start out all zeros,
    which is silent too."""
    return amp_codes(rumble[:4]) == (0, 0) and amp_codes(rumble[4:]) == (0, 0)


class FakeSwitchPad(UHIDDevice):
    def __init__(self, mac="fa:ce:00:00:20:09", pacing="clumped"):
        super().__init__()
        self.name = "Pro Controller"
        self.info = (BUS_BLUETOOTH, 0x057E, 0x2009)
        self.phys = "fake-switch-pad"
        self.rdesc = RDESC
        self.uniq = mac.lower()
        self.mac = bytes.fromhex(mac.replace(":", ""))
        self.pacing = pacing
        self.timer = 0
        self.streaming = False  # after the driver sets report mode 0x30
        self.subcmds = []       # subcommand ids, in order
        self.out = []           # (monotonic, report id, rumble bytes, subcmd id or None)
        self.inputs = 0
        # Buttons held, as the full report's three button bytes say them
        # (right, shared, left): ZR is right's 0x80, ZL left's 0x80.
        self.buttons = [0, 0, 0]
        self._next = 0.0
        self._run = False
        self._thread = None

    # ── What the pad is sent ──

    def output_report(self, data, size, rtype):
        d = bytes(data[:size])
        if len(d) < 10 or d[0] not in (0x01, 0x10):
            return
        sub = d[10] if d[0] == 0x01 and len(d) > 10 else None
        self.out.append((time.monotonic(), d[0], d[2:10], sub))
        if sub is not None:
            self.subcmds.append(sub)
            self._reply(sub, d[11:])

    def _header(self, rid):
        self.timer = (self.timer + 1) & 0xFF
        # battery full, sticks centred, the vibrator byte hid-nintendo wants
        # non-zero before it refreshes a rumble
        return bytearray([rid, self.timer, 0x8E, *self.buttons,
                          0x00, 0x08, 0x80, 0x00, 0x08, 0x80, 0x80])

    def _reply(self, sub, args):
        rep = self._header(0x21)
        data = b""
        ack = 0x80
        if sub == 0x02:  # device info: firmware, type (Pro Controller), MAC
            ack, data = 0x82, bytes([0x04, 0x33, 0x03, 0x02]) + self.mac + b"\x01\x01"
        elif sub == 0x10:  # SPI flash read
            addr, n = struct.unpack_from("<IB", args)
            ack = 0x90
            data = args[:5] + FLASH.get(addr, b"\xff" * n)[:n].ljust(n, b"\xff")
        elif sub == 0x03 and args[:1] == b"\x30":
            self.streaming = True
        rep += bytes([ack, sub]) + data
        rep = rep.ljust(49, b"\x00")
        self.call_input_event(rep)

    # ── What the pad sends ──

    def _full_report(self):
        rep = self._header(0x30)
        # Lying flat and still, unless its motors are running: like the
        # 8BitDo, it keeps them going ~150 ms past the last rumble packet.
        z = 4096
        if self.out and not is_silent(self.out[-1][2]) and time.monotonic() - self.out[-1][0] < 0.15:
            z += 2000 if self.timer & 1 else -2000
        imu = struct.pack("<6h", 0, 0, z, 0, 0, 0) * 3
        self.call_input_event(bytes(rep + imu))
        self.inputs += 1

    def _tick(self, now):
        if not self.streaming or now < self._next:
            return
        if self.pacing == "even":
            self._full_report()
            self._next = max(self._next + 0.015, now)
        else:
            for _ in range(4):
                self._full_report()
            self._next = max(self._next + 0.040, now)

    def _loop(self):
        while self._run:
            UHIDDevice.dispatch(0.001)
            self._tick(time.monotonic())

    def up(self):
        """Create the device and run it on a thread."""
        self.create_kernel_device()
        self._run = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def down(self):
        """Disconnect it."""
        self._run = False
        if self._thread:
            self._thread.join(2)
            self._thread = None
        self.destroy()

    # ── Where it is ──

    def evdev(self, name="Pro Controller"):
        """/dev/input/eventN of the driver's input device by that name."""
        for n in sorted(os.listdir("/sys/class/input")):
            if not n.startswith("event"):
                continue
            base = f"/sys/class/input/{n}/device"
            try:
                if (open(f"{base}/uniq").read().strip().lower() == self.uniq
                        and open(f"{base}/name").read().strip() == name):
                    return f"/dev/input/{n}"
            except OSError:
                pass
        return None

    def wait_ready(self, timeout=10.0):
        """Until hid-nintendo has finished setting it up."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.streaming and self.evdev() and 0x48 in self.subcmds:
                time.sleep(0.3)  # the driver's last steps after the input devices appear
                return True
            time.sleep(0.05)
        return False

    def rumble_reports(self, since=0.0, until=None):
        """Output reports carrying a rumble that isn't silence: [(t, id, bytes)]."""
        return [(t, rid, r) for t, rid, r, _ in self.out
                if t >= since and (until is None or t <= until) and not is_silent(r)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pacing", choices=("even", "clumped"), default="clumped")
    ap.add_argument("--seconds", type=float, default=5.0)
    ap.add_argument("--mac", default="fa:ce:00:00:20:09")
    a = ap.parse_args()
    pad = FakeSwitchPad(a.mac, a.pacing).up()
    try:
        ok = pad.wait_ready()
        print(f"ready: {ok}; input node {pad.evdev()}, motion {pad.evdev('Pro Controller (IMU)')}; "
              f"subcommands {[hex(s) for s in pad.subcmds]}", flush=True)
        time.sleep(a.seconds)
        print(f"{pad.inputs} input reports; {len(pad.out)} output reports, "
              f"{len(pad.rumble_reports())} with a rumble", flush=True)
    finally:
        pad.down()


if __name__ == "__main__":
    main()
