#!/usr/bin/python3
"""Exercise physical, local-only, Steam Input and Switch hidraw paths in QEMU."""
import grp
import json
import os
from pathlib import Path
import select
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
from evdev import AbsInfo, UInput, ecodes as e

UHID_DESTROY = 1
UHID_OUTPUT = 6
UHID_CREATE2 = 11
UHID_INPUT2 = 12
BUS_USB = 0x03
BUS_BLUETOOTH = 0x05

GENERIC_HID_RDESC = bytes([
    0x06, 0x00, 0xFF, 0x09, 0x01, 0xA1, 0x01,
    0x09, 0x02, 0x15, 0x00, 0x26, 0xFF, 0x00, 0x75, 0x08, 0x95, 0x08, 0x81, 0x02,
    0xC0,
])


def _switch_report(rid, usage, count, main):
    return [0x85, rid, 0x09, usage, 0x75, 0x08, 0x95, count, main, 0x02]


SWITCH_RDESC = bytes(
    [0x05, 0x01, 0x09, 0x05, 0xA1, 0x01,
     0x06, 0x01, 0xFF, 0x15, 0x00, 0x26, 0xFF, 0x00]
    + _switch_report(0x21, 0x21, 48, 0x81)
    + _switch_report(0x30, 0x30, 48, 0x81)
    + _switch_report(0x3F, 0x3F, 11, 0x81)
    + _switch_report(0x01, 0x01, 48, 0x91)
    + _switch_report(0x10, 0x10, 9, 0x91)
    + [0xC0])


def _pack12(a, b):
    return bytes([a & 0xFF, ((a >> 8) & 0x0F) | ((b & 0x0F) << 4), (b >> 4) & 0xFF])


SWITCH_FLASH = {
    0x8010: b"\xff\xff", 0x801B: b"\xff\xff", 0x8026: b"\xff\xff",
    0x603D: _pack12(0x600, 0x600) + _pack12(0x800, 0x800) + _pack12(0x600, 0x600),
    0x6046: _pack12(0x800, 0x800) + _pack12(0x600, 0x600) + _pack12(0x600, 0x600),
    0x6020: struct.pack("<12h", 0, 0, 0, 0x4000, 0x4000, 0x4000, 0, 0, 0, 0x343B, 0x343B, 0x343B),
}


def _switch_amp(motor):
    hf = (motor[1] & 0xFE) >> 1
    lf = max(0, (motor[3] - 0x40) * 2 + (motor[2] >> 7)) if motor[3] >= 0x40 else 0
    return hf, lf


def _switch_silent(rumble):
    return _switch_amp(rumble[:4]) == (0, 0) and _switch_amp(rumble[4:]) == (0, 0)


class UhidDevice:
    """Minimal userspace HID device for testing udev hidraw permissions."""

    def __init__(self, name, bus, vendor, product, rdesc=GENERIC_HID_RDESC, phys="qa/uhid", uniq=""):
        self.bus, self.vendor, self.product, self.uniq = bus, vendor, product, uniq
        self.fd = os.open("/dev/uhid", os.O_RDWR | os.O_CLOEXEC)
        req = struct.pack("<I128s64s64sHHIIII", UHID_CREATE2, name.encode(), phys.encode(),
                          uniq.encode(), len(rdesc), bus, vendor, product, 1, 0) + rdesc
        os.write(self.fd, req)

    def send_input(self, data):
        os.write(self.fd, struct.pack("<IH", UHID_INPUT2, len(data)) + data)

    def hidraw_path(self, timeout=5.0):
        prefix = f"{self.bus:04X}:{self.vendor:04X}:{self.product:04X}."
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for dev in sorted(Path("/sys/bus/hid/devices").glob(f"{prefix}*")):
                if self.uniq and (dev / "uevent").read_text().find(f"HID_UNIQ={self.uniq}") == -1:
                    continue
                nodes = sorted((dev / "hidraw").glob("hidraw*")) if (dev / "hidraw").exists() else []
                if nodes and (Path("/dev") / nodes[0].name).exists():
                    return Path("/dev") / nodes[0].name
            time.sleep(0.05)
        raise AssertionError(f"No hidraw node appeared for {prefix} ({self.uniq})")

    def close(self):
        if self.fd is not None:
            try:
                os.write(self.fd, struct.pack("<I", UHID_DESTROY))
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class FakeSwitchPad(UhidDevice):
    """Bluetooth Switch Pro Controller driven by hid-nintendo for hidraw rumble checks."""

    def __init__(self, mac="fa:ce:00:00:20:09"):
        self.mac_bytes = bytes.fromhex(mac.replace(":", ""))
        self.timer = 0
        self.zl = False
        self.streaming = False
        self.subcmds = []
        self.rumble_reports = []
        self._stop = threading.Event()
        super().__init__("Pro Controller", BUS_BLUETOOTH, 0x057E, 0x2009, SWITCH_RDESC,
                         phys="qa/switch-bt", uniq=mac.lower())
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _header(self, rid):
        self.timer = (self.timer + 1) & 0xFF
        left = 0x80 if self.zl else 0x00
        return bytearray([rid, self.timer, 0x8E, 0, 0, left,
                          0x00, 0x08, 0x80, 0x00, 0x08, 0x80, 0x80])

    def _reply(self, sub, args):
        rep = self._header(0x21)
        ack, data = 0x80, b""
        if sub == 0x02:
            ack, data = 0x82, bytes([0x04, 0x33, 0x03, 0x02]) + self.mac_bytes + b"\x01\x01"
        elif sub == 0x10:
            addr, n = struct.unpack_from("<IB", args)
            ack = 0x90
            data = args[:5] + SWITCH_FLASH.get(addr, b"\xff" * n)[:n].ljust(n, b"\xff")
        elif sub == 0x03 and args[:1] == b"\x30":
            self.streaming = True
        rep += bytes([ack, sub]) + data
        self.send_input(bytes(rep.ljust(49, b"\x00")))

    def _run(self):
        next_report = 0.0
        while not self._stop.is_set():
            ready, _, _ = select.select([self.fd], [], [], 0.002)
            if ready:
                try:
                    raw = os.read(self.fd, 4380)
                except OSError:
                    break
                if len(raw) >= 4:
                    ev_type = struct.unpack_from("<I", raw, 0)[0]
                    if ev_type == UHID_OUTPUT and len(raw) >= 4 + 4096 + 2:
                        size = struct.unpack_from("<H", raw, 4 + 4096)[0]
                        d = raw[4:4 + size]
                        if len(d) >= 10 and d[0] in (0x01, 0x10):
                            if d[0] == 0x10:
                                self.rumble_reports.append((time.monotonic(), d[2:10]))
                            elif len(d) > 10:
                                self.subcmds.append(d[10])
                                self._reply(d[10], d[11:])
            now = time.monotonic()
            if self.streaming and now >= next_report:
                rep = self._header(0x30)
                imu = struct.pack("<6h", 0, 0, 4096, 0, 0, 0) * 3
                try:
                    self.send_input(bytes(rep + imu))
                except OSError:
                    break
                next_report = max(next_report + 0.012, now)

    def wait_ready(self, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.streaming and 0x48 in self.subcmds:
                for n in sorted(os.listdir("/sys/class/input")):
                    if not n.startswith("event"):
                        continue
                    base = Path("/sys/class/input") / n / "device"
                    try:
                        if (base / "uniq").read_text().strip().lower() == self.uniq:
                            return self.hidraw_path(timeout=2.0)
                    except OSError:
                        pass
            time.sleep(0.05)
        raise AssertionError(f"hid-nintendo did not finish Switch Pro setup (subcmds={self.subcmds})")

    def close(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(2)
        super().close()


def check_hidraw_node(path, expected_switch):
    props = subprocess.check_output(["udevadm", "info", "-q", "property", str(path)], text=True)
    lines = set(props.splitlines())
    st = path.stat()
    input_gid = grp.getgrnam("input").gr_gid
    assert "ID_SEAT=seat-couchmix-input" in lines, (path, props)
    assert "uaccess" not in next((ln.split("=", 1)[1] for ln in lines if ln.startswith("TAGS=")), ""), (path, props)
    if expected_switch:
        assert "COUCHMIX_SWITCH_HIDRAW=1" in lines, (path, props)
        assert (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) == (0, input_gid, 0o660), (path, st)
    else:
        assert "COUCHMIX_SWITCH_HIDRAW=1" not in lines, (path, props)
        assert (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) == (0, 0, 0o600), (path, st)
    for user, flag, expected in (
        ("couchmix", "-r", False), ("couchmix", "-w", False),
        ("couchmix-input", "-r", expected_switch), ("couchmix-input", "-w", expected_switch),
    ):
        ok = subprocess.run(["runuser", "-u", user, "--", "test", flag, path]).returncode == 0
        assert ok == expected, (user, flag, path, ok, st, props)


stick = AbsInfo(0, -32768, 32767, 0, 0, 0)
caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_NORTH, e.BTN_WEST, e.BTN_MODE],
        e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick)]}
with UInput(caps, name="Couchmix QA controller", phys="qa/usb0") as physical, \
     UInput(caps, name="Couchmix QA clone", phys="couchmix/pad9") as clone, \
     UInput(caps, name="Couchmix QA local clone", phys="couchmix/local/pad8") as local:
    subprocess.run(["udevadm", "settle"], check=True)
    real = Path(physical.device.path)
    event = Path(clone.device.path)
    by_slot = Path("/dev/couchmix-pads/event9")
    by_kernel = by_slot.parent / "by-kernel" / event.name
    for _ in range(30):
        if by_kernel.exists():
            break
        time.sleep(0.1)
    props = subprocess.check_output(["udevadm", "info", "-q", "property", str(real)], text=True)
    assert "ID_INPUT_JOYSTICK=1" in props, props
    access = [
        ("couchmix", real, False), ("couchmix-input", real, True),
        ("couchmix", event, True), ("couchmix", by_slot, True), ("couchmix", by_kernel, True),
        ("couchmix", Path(local.device.path), False), ("couchmix", by_slot.parent / "event8", True),
        ("couchmix", Path("/dev/uinput"), True),
    ]
    for node, session_access in ((real, False), (Path(local.device.path), False), (event, True)):
        joysticks = list((Path("/sys/class/input") / node.name / "device").glob("js*"))
        assert joysticks, node
        for js in joysticks:
            access.extend([("couchmix", real.parent / js.name, session_access),
                           ("couchmix-input", real.parent / js.name, True)])
    for user, path, expected in access:
        ok = subprocess.run(["runuser", "-u", user, "--", "test", "-r", path]).returncode == 0
        assert ok == expected, (user, path, ok, path.stat(), subprocess.check_output(["id", user], text=True),
                                subprocess.check_output(["udevadm", "info", "-q", "property", path], text=True))
    # Existing physical non-Switch USB HID devices (the QEMU USB keyboard) stay root-only.
    hidraw = list(Path("/dev").glob("hidraw*"))
    assert hidraw, "No physical USB HID device in the guest"
    for path in hidraw:
        check_hidraw_node(path, expected_switch=False)

    # Verify Switch hidraw permissions (BT + USB) stay limited to Nintendo HID nodes,
    # and that couchmix-input can drive Switch Pro rumble over hidraw.
    subprocess.run(["modprobe", "uhid"], check=True)
    with UhidDevice("Couchmix QA non-Nintendo HID", BUS_BLUETOOTH, 0x1234, 0x5678, uniq="qa:00:00:00:00:01") as other_hid, \
         UhidDevice("Couchmix QA Nintendo USB HID", BUS_USB, 0x057E, 0x0001, uniq="qa:00:00:00:00:02") as usb_nintendo, \
         FakeSwitchPad("fa:ce:00:00:20:09") as switch_pad:
        switch_hidraw = switch_pad.wait_ready()
        other_hidraw = other_hid.hidraw_path()
        usb_nintendo_hidraw = usb_nintendo.hidraw_path()
        subprocess.run(["udevadm", "settle"], check=True)
        check_hidraw_node(other_hidraw, expected_switch=False)
        check_hidraw_node(usb_nintendo_hidraw, expected_switch=True)
        check_hidraw_node(switch_hidraw, expected_switch=True)

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect("/run/couchmix-input/couchmix-input.sock")
            sock.setblocking(False)
            buf = bytearray()

            def next_msg(deadline):
                while True:
                    nl = buf.find(b"\n")
                    if nl != -1:
                        line = bytes(buf[:nl])
                        del buf[:nl + 1]
                        return json.loads(line)
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        return None
                    ready, _, _ = select.select([sock], [], [], min(rem, 0.2))
                    if not ready:
                        continue
                    chunk = sock.recv(4096)
                    if not chunk:
                        return None
                    buf.extend(chunk)

            key = "fa:ce:00:00:20:09"
            deadline = time.monotonic() + 10.0
            seen = False
            messages = []
            while time.monotonic() < deadline:
                msg = next_msg(deadline)
                if msg is None:
                    break
                messages.append(msg)
                if msg.get("event") == "pads" and any(p.get("key") == key for p in msg.get("pads", [])):
                    seen = True
                    break
            assert seen, (
                "couchmix-input did not enumerate the Switch Pro Controller",
                messages,
                Path("/var/log/couchmix-input/input.jsonl").read_text() if Path("/var/log/couchmix-input/input.jsonl").exists() else None,
                [(n.name, (n / "device/name").read_text().strip() if (n / "device/name").exists() else "",
                  (n / "device/uniq").read_text().strip() if (n / "device/uniq").exists() else "")
                 for n in sorted(Path("/sys/class/input").glob("event*"))],
            )
            sock.sendall((json.dumps({"cmd": "test_pad", "key": key}) + "\n").encode())
            reply_deadline = time.monotonic() + 5.0
            reply = None
            while time.monotonic() < reply_deadline:
                msg = next_msg(reply_deadline)
                if msg and msg.get("reply_to") == "test_pad":
                    reply = msg
                    break
            assert reply and reply.get("ok"), reply
            switch_pad.rumble_reports.clear()
            switch_pad.zl = True
            rumble_deadline = time.monotonic() + 5.0
            while time.monotonic() < rumble_deadline:
                if any(not _switch_silent(r) for _, r in switch_pad.rumble_reports):
                    break
                time.sleep(0.05)
            assert any(not _switch_silent(r) for _, r in switch_pad.rumble_reports), (
                "Switch Pro Controller did not receive hidraw rumble reports", switch_pad.rumble_reports)
            switch_pad.zl = False
            sock.sendall((json.dumps({"cmd": "test_pad", "key": None}) + "\n").encode())
            stop_deadline = time.monotonic() + 5.0
            while time.monotonic() < stop_deadline:
                if switch_pad.rumble_reports and _switch_silent(switch_pad.rumble_reports[-1][1]):
                    break
                time.sleep(0.05)
            assert switch_pad.rumble_reports and _switch_silent(switch_pad.rumble_reports[-1][1]), switch_pad.rumble_reports
        log_path = Path("/var/log/couchmix-input/input.jsonl")
        log_deadline = time.monotonic() + 5.0
        rumble_paths = []
        while time.monotonic() < log_deadline:
            if log_path.exists():
                entries = [json.loads(ln) for ln in log_path.read_text().splitlines() if ln]
                rumble_paths = [e for e in entries if e.get("kind") == "rumble_path" and e.get("key") == key]
                if rumble_paths:
                    break
            time.sleep(0.05)
        assert rumble_paths and rumble_paths[-1].get("path") == "hidraw" and rumble_paths[-1].get("node") == str(switch_hidraw), rumble_paths

    assert by_slot.stat().st_rdev == by_kernel.stat().st_rdev == event.stat().st_rdev
    # Run the remapper with the real session's credentials. Its input is a
    # Couchmix clone; the game opens its Valve virtual output via /dev/input.
    remapper = """
import subprocess, sys
from contextlib import closing
from pathlib import Path
from evdev import AbsInfo, InputDevice, UInput, ecodes as e
caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST], e.EV_ABS: [(e.ABS_X, AbsInfo(0, -1, 1, 0, 0, 0)),
                                                         (e.ABS_Y, AbsInfo(0, -1, 1, 0, 0, 0))]}
with closing(InputDevice(sys.argv[1])) as source, UInput(caps, name="Microsoft X-Box 360 pad 0",
        vendor=0x28de, product=0x11ff, phys="") as output:
    subprocess.run(["udevadm", "settle"], check=True)
    node = output.device.path
    props = subprocess.check_output(["udevadm", "info", "-q", "property", node], text=True)
    assert "COUCHMIX_STEAM_VIRTUAL=1" in props, props
    assert not (Path("/dev/couchmix-pads/by-kernel") / Path(node).name).exists()
    print("ready", flush=True)
    for event in source.read_loop():
        if event.type == e.EV_KEY and event.code == e.BTN_EAST:
            output.write(e.EV_KEY, e.BTN_SOUTH, event.value)
            output.syn()
            if event.value == 0:
                break
    sys.stdin.readline()  # keep the output device attached until the game exits
"""
    player = ["runuser", "-u", "couchmix", "--", "timeout", "15"]
    with tempfile.TemporaryDirectory() as folder, subprocess.Popen(
            [*player, "python3", "-c", remapper, str(event)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True) as remap:
        assert remap.stdout.readline().strip() == "ready"
        game_dir = Path(folder)
        game_dir.chmod(0o755)
        (game_dir / "conf.lua").write_text(
            "function love.conf(t) t.window=false; t.modules.graphics=false; t.modules.audio=false end")
        (game_dir / "main.lua").write_text("""
local pad, signals, released = nil, {}, nil
function love.load()
    io.stdout:setvbuf("no")
    for _, j in ipairs(love.joystick.getJoysticks()) do
        local vendor, product = j:getDeviceInfo()
        if vendor == 0x28de and product == 0x11ff then pad = j end
    end
    assert(pad, "SDL did not enumerate the remapped pad")
    print("ready")
end
function love.joystickpressed(j, b)
    if j == pad then table.insert(signals, "press" .. b) end
end
function love.joystickreleased(j, b)
    if j == pad then table.insert(signals, "release" .. b); released = love.timer.getTime() end
end
function love.update()
    if released and love.timer.getTime() - released > 0.1 then
        local result = table.concat(signals, ",")
        print(result)
        love.event.quit(result == "press1,release1" and 0 or 1)
    end
end
""")
        # Steam enables this SDL hint for the games that consume its virtual output.
        with subprocess.Popen([*player, "env", "SDL_GAMECONTROLLER_ALLOW_STEAM_VIRTUAL_GAMEPAD=1",
                               "SDL_VIDEODRIVER=dummy", "SDL_JOYSTICK_HIDAPI=0",
                               "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1", "love", folder],
                              stdout=subprocess.PIPE, text=True) as game:
            started = game.stdout.readline().strip()
            assert started == "ready", (started, game.stdout.read())
            for value in (1, 0):
                clone.write(e.EV_KEY, e.BTN_EAST, value)
                clone.syn()
                time.sleep(.05)
            result = game.communicate(timeout=10)[0].strip()
            assert game.returncode == 0 and result == "press1,release1", result
        remap.stdin.close()
        assert remap.wait(timeout=20) == 0
print("Physical inputs stayed private, hidraw access stayed limited to Nintendo controllers (with Switch rumble), and a LÖVE game received one remapped press and release through SDL.")
