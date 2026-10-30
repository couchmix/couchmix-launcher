#!/usr/bin/env python3
"""fake_pads.py: Bluetooth PlayStation pads made of uhid, for tests on the Pi.

A uhid device is a HID device the real kernel driver binds to: these come up
through hid-playstation exactly as a DualShock 4 or DualSense paired over
Bluetooth would, with the pad's MAC as `uniq`, player LEDs, a battery and
force feedback. uinput pads (milestone 001) can't set `uniq`, so the slot
and reconnect tests need these. Built on hid-tools, the library the kernel's
own HID selftests use.

  fake_pads.py serve [--socket PATH]

Commands, one JSON object per line on the socket; each gets one reply:
  {"cmd": "add", "id": "p1", "kind": "ds4"|"ds5", "mac": "aa:bb:cc:dd:ee:01",
   "rate_hz": 250}                    connect a pad; reply has its event nodes
  {"cmd": "press", "id": "p1", "button": "south", "hold_ms": 100}
  {"cmd": "hold", "id": "p1", "button": "east", "down": true}
  {"cmd": "silent", "id": "p1", "on": true}
                                     stop sending reports without
                                     disconnecting, like a pad out of range
  {"cmd": "remove", "id": "p1"}      disconnect
  {"cmd": "battery", "id": "p1", "percent": 40, "charging": false}
  {"cmd": "rumble", "id": "p1"}      the motor values the driver has sent,
                                     [[monotonic, strong, weak], ...]
  {"cmd": "list"}

Needs read/write on /dev/uhid (console/pi/setup.sh adds a udev rule for the
input group) and hid-tools (setup.sh puts it in ~/couchmix/venv).
"""

import argparse
import json
import os
import selectors
import socket
import sys
import time

import struct

import hidtools.uhid
from hidtools.device.sony_gamepad import PS4ControllerBluetooth, PS5ControllerBluetooth
from hidtools.uhid import UHIDDevice


class _CreateWithVersion:
    """hid-tools creates every uhid device with HID version 0.

    The version matters here: hid-playstation reports version | 0x8000 to
    evdev, and SDL picks a pad's mapping by the full GUID, version included.
    A real DualShock 4 or DualSense over Bluetooth is version 0x0100 (0x8100
    after the driver), which SDL maps with A on the bottom button; at 0x8000
    it falls back to an old hid-sony layout with A on the right one. So patch
    the version into hid-tools' UHID_CREATE2 request.
    """
    version = 0x0100

    def __getattr__(self, name):
        return getattr(struct, name)

    def pack(self, fmt, *args):
        if fmt.startswith("< L 128s 64s 64s H H L L L L") and args \
                and args[0] == UHIDDevice._UHID_CREATE2:
            args = list(args)
            args[8] = self.version
        return struct.pack(fmt, *args)


hidtools.uhid.struct = _CreateWithVersion()

# hid-tools' PlayStation button indexes.
BUTTONS = {"west": 1, "south": 2, "east": 3, "north": 4, "l1": 5, "r1": 6, "l2": 7,
           "r2": 8, "select": 9, "start": 10, "l3": 11, "r3": 12, "home": 13}


def recording(base, motor_offsets):
    """A subclass that records the motor bytes of the driver's output reports."""

    class Recording(base):
        def __init__(self):
            super().__init__()
            self.rumble = []

        def output_report(self, data, size, rtype):
            data = list(data)
            strong_at, weak_at = motor_offsets
            if len(data) > max(strong_at, weak_at):
                m = (data[strong_at], data[weak_at])
                if not self.rumble or self.rumble[-1][1:] != list(m):
                    self.rumble.append([round(time.monotonic(), 4), *m])
            try:
                super().output_report(data, size, rtype)
            except Exception:
                pass

    return Recording


# Output report 0x11 (DS4 over Bluetooth): report id, hw_control,
# audio_control, valid_flag0, valid_flag1, reserved, motor_right (weak),
# motor_left (strong). Output report 0x31 (DualSense over Bluetooth): report
# id, seq_tag, tag, valid_flag0, valid_flag1, motor_right, motor_left.
KINDS = {
    "ds4": recording(PS4ControllerBluetooth, (7, 6)),
    "ds5": recording(PS5ControllerBluetooth, (6, 5)),
}


class Pad:
    def __init__(self, kind, mac, rate_hz):
        self.dev = KINDS[kind]()
        # hid-tools leaves the PS button (13) out of the buttons it reports.
        self.dev.buttons = tuple(range(1, 14))
        if mac:
            self.dev.uniq = mac.lower()
        self.dev.create_kernel_device()
        self.period = 1.0 / rate_hz
        self.next = time.monotonic()
        self.silent = False
        self.release_at = {}  # button index -> monotonic

    def nodes(self):
        """{eventN: name} for this pad's input nodes (pad, motion, touchpad)."""
        out = {}
        for n in sorted(os.listdir("/sys/class/input")):
            if not n.startswith("event"):
                continue
            base = f"/sys/class/input/{n}/device"
            try:
                if open(f"{base}/uniq").read().strip().lower() == self.dev.uniq:
                    out[n] = open(f"{base}/name").read().strip()
            except OSError:
                pass
        return out

    def send(self, buttons=None):
        self.dev.event(buttons=buttons)

    def tick(self, now):
        due = [b for b, t in self.release_at.items() if t <= now]
        if due:
            for b in due:
                del self.release_at[b]
            self.send({b: False for b in due})
        if not self.silent and now >= self.next:
            self.send()
            self.next = now + self.period


class Server:
    def __init__(self, path):
        self.pads = {}
        if os.path.exists(path):
            os.remove(path)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        self.srv.setblocking(False)
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.srv, selectors.EVENT_READ)
        self.bufs = {}

    def handle(self, msg):
        cmd, pid = msg.get("cmd"), msg.get("id")
        if cmd == "list":
            return {"ok": True, "pads": {k: {"uniq": p.dev.uniq, "nodes": p.nodes(),
                                             "silent": p.silent}
                                         for k, p in self.pads.items()}}
        if cmd == "add":
            if pid in self.pads:
                return {"ok": False, "error": f"{pid} exists"}
            pad = Pad(msg.get("kind", "ds4"), msg.get("mac"), msg.get("rate_hz", 250))
            self.pads[pid] = pad
            deadline = time.monotonic() + 5
            while not pad.dev.is_ready() and time.monotonic() < deadline:
                UHIDDevice.dispatch(0.05)
                pad.tick(time.monotonic())
            return {"ok": bool(pad.dev.is_ready()), "uniq": pad.dev.uniq, "nodes": pad.nodes()}
        pad = self.pads.get(pid)
        if not pad:
            return {"ok": False, "error": f"no pad {pid!r}"}
        if cmd in ("press", "hold"):
            b = BUTTONS.get(msg.get("button", "south"))
            if not b:
                return {"ok": False, "error": f"unknown button {msg.get('button')!r}"}
            down = True if cmd == "press" else bool(msg.get("down", True))
            pad.send({b: down})
            if cmd == "press":
                pad.release_at[b] = time.monotonic() + msg.get("hold_ms", 100) / 1000
            return {"ok": True, "t": time.monotonic()}
        if cmd == "silent":
            pad.silent = bool(msg.get("on", True))
            return {"ok": True}
        if cmd == "remove":
            pad.dev.destroy()
            del self.pads[pid]
            return {"ok": True}
        if cmd == "battery":
            pad.dev.battery.capacity = int(msg.get("percent", 100))
            pad.dev.battery.cable_connected = bool(msg.get("charging", False))
            return {"ok": True}
        if cmd == "rumble":
            return {"ok": True, "rumble": pad.dev.rumble}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def serve(self):
        while True:
            UHIDDevice.dispatch(0.001)
            now = time.monotonic()
            for pad in list(self.pads.values()):
                pad.tick(now)
            for key, _ in self.sel.select(timeout=0):
                if key.fileobj is self.srv:
                    conn, _ = self.srv.accept()
                    conn.setblocking(False)
                    self.sel.register(conn, selectors.EVENT_READ)
                    self.bufs[conn] = b""
                    continue
                conn = key.fileobj
                try:
                    data = conn.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    self.sel.unregister(conn)
                    self.bufs.pop(conn, None)
                    conn.close()
                    continue
                self.bufs[conn] += data
                while b"\n" in self.bufs[conn]:
                    line, self.bufs[conn] = self.bufs[conn].split(b"\n", 1)
                    try:
                        reply = self.handle(json.loads(line))
                    except Exception as e:  # noqa: BLE001 -- report it to the client
                        reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                    conn.sendall((json.dumps(reply) + "\n").encode())


class Client:
    """For tests: fake_pads.Client(path).call("add", id="p1", kind="ds4")."""

    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(path)
        self.f = self.s.makefile("r")

    def call(self, cmd, **kw):
        self.s.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        return json.loads(self.f.readline())


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("cmd", choices=["serve"])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix-fakepads.sock"))
    args = p.parse_args()
    Server(args.socket).serve()


if __name__ == "__main__":
    sys.exit(main())
