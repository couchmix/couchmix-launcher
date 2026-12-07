#!/usr/bin/python3
"""Exercise the image's udev rules with two synthetic evdev controllers in QEMU."""
from pathlib import Path
import subprocess
import time
from evdev import AbsInfo, UInput, ecodes as e

stick = AbsInfo(0, -32768, 32767, 0, 0, 0)
caps = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_EAST, e.BTN_NORTH, e.BTN_WEST, e.BTN_MODE],
        e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick)]}
with UInput(caps, name="Couchmix QA controller", phys="qa/usb0") as physical, \
     UInput(caps, name="Couchmix QA clone", phys="couchmix/pad9") as clone:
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
        ("couchmix", Path("/dev/uinput"), False),
    ]
    # The QEMU USB keyboard also exercises the raw-HID path used by Steam Input.
    hidraw = list(Path("/dev").glob("hidraw*"))
    assert hidraw, "No physical USB HID device in the guest"
    for path in hidraw:
        access.extend([("couchmix", path, False), ("couchmix-input", path, True)])
    for user, path, expected in access:
        ok = subprocess.run(["runuser", "-u", user, "--", "test", "-r", path]).returncode == 0
        assert ok == expected, (user, path, ok)
    assert by_slot.stat().st_rdev == by_kernel.stat().st_rdev == event.stat().st_rdev
print("Input service has exclusive physical pad and HID access. The session can open both clone aliases.")
