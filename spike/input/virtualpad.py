"""The pads a game sees (milestone 021): one uinput gamepad per player
slot, "Couchmix Pad N", which couchmix-input feeds from the real pad in
that slot while the game has the pads.

A game reads only these. The jail's /dev/input is /dev/couchmix-pads, where
each virtual pad's node is made as it appears (by the udev rule
71-couchmix-pads.rules on the console, or here when we're root, as in the
sim); real pads and keyboards aren't there at all.

A virtual pad follows the kernel's gamepad layout, which SDL maps by
itself (SDL's positions: a b x y on BTN_SOUTH, BTN_EAST, BTN_X, BTN_Y), with
both sticks, both triggers, the d-pad as a hat, and rumble. It has no Home:
Home stays the console's. Rumble a game asks for (a force-feedback upload,
then play) comes back here as a request for the real pad's motors.
"""

import fcntl
import os

try:
    from evdev import AbsInfo, UInput, ecodes as e
except ImportError:  # the Mac's Python: the mapping is still testable
    AbsInfo = UInput = e = None

NAME = "Couchmix Pad"
VENDOR, PRODUCT, VERSION = 0x1209, 0xC0C1, 1  # pid.codes' open range: ours alone on a console
PADS_DIR = "/dev/couchmix-pads"
UI_GET_SYSNAME = (2 << 30) | (64 << 16) | (ord("U") << 8) | 44

# SDL_GameControllerButton -> evdev key, as SDL's own mapping of a gamepad
# with these keys reads them back (checked in the sim: a b x y back start
# leftstick rightstick leftshoulder rightshoulder).
BTN_SOUTH, BTN_EAST, BTN_X, BTN_Y = 0x130, 0x131, 0x133, 0x134
BTN_TL, BTN_TR, BTN_SELECT, BTN_START, BTN_THUMBL, BTN_THUMBR = 0x136, 0x137, 0x13A, 0x13B, 0x13D, 0x13E
BUTTONS = {0: BTN_SOUTH, 1: BTN_EAST, 2: BTN_X, 3: BTN_Y, 4: BTN_SELECT, 6: BTN_START,
           7: BTN_THUMBL, 8: BTN_THUMBR, 9: BTN_TL, 10: BTN_TR}
DPAD = {11: ("y", -1), 12: ("y", 1), 13: ("x", -1), 14: ("x", 1)}  # SDL's up down left right
EV_SYN, EV_KEY, EV_ABS, EV_FF, EV_UINPUT = 0, 1, 3, 0x15, 0x0101
ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ, ABS_HAT0X, ABS_HAT0Y = 0, 1, 2, 3, 4, 5, 0x10, 0x11
# SDL_GameControllerAxis -> evdev axis: left x/y, right x/y, then the triggers.
AXES = {0: ABS_X, 1: ABS_Y, 2: ABS_RX, 3: ABS_RY, 4: ABS_Z, 5: ABS_RZ}
UI_FF_UPLOAD, UI_FF_ERASE = 1, 2
FF_RUMBLE = 0x50


def capabilities():
    stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
    trigger = AbsInfo(0, 0, 32767, 0, 0, 0)
    hat = AbsInfo(0, -1, 1, 0, 0, 0)
    return {e.EV_KEY: sorted(set(BUTTONS.values())),
            e.EV_ABS: [(ABS_X, stick), (ABS_Y, stick), (ABS_RX, stick), (ABS_RY, stick),
                       (ABS_Z, trigger), (ABS_RZ, trigger), (ABS_HAT0X, hat), (ABS_HAT0Y, hat)],
            e.EV_FF: [FF_RUMBLE]}


def is_ours(name):
    return bool(name) and (name == NAME or name.startswith(NAME + " "))


class VirtualPad:
    """One slot's virtual pad. button() and axis() take SDL's numbers and
    values, as couchmix-input reads the real pad; zero() lets everything go
    (a pause: the game sees nothing held while the launcher has the pads)."""

    def __init__(self, slot, uinput=None, pads_dir=PADS_DIR):
        self.slot = slot
        self.ui = uinput or UInput(capabilities(), name=f"{NAME} {slot + 1}", vendor=VENDOR, product=PRODUCT,
                                   version=VERSION, bustype=0x03, phys=f"couchmix/pad{slot}", max_effects=16)
        self.pads_dir = pads_dir
        self.node = None  # eventN
        self.dev = None  # (major, minor)
        self.published = None  # the node we made in pads_dir, if we did
        self.held = set()  # evdev keys down
        self.abs = {}  # evdev axis -> value
        self.hat = {"x": {}, "y": {}}  # d-pad: direction -> held, per axis
        self.effects = {}  # effect id -> (strong, weak, ms)
        self.find_node()

    @property
    def fd(self):
        return self.ui.fd

    def find_node(self):
        buf = bytearray(64)
        try:
            fcntl.ioctl(self.ui.fd, UI_GET_SYSNAME, buf)
        except OSError:
            return
        sysname = bytes(buf).split(b"\0")[0].decode()
        base = f"/sys/devices/virtual/input/{sysname}"
        try:
            self.node = next(d for d in sorted(os.listdir(base)) if d.startswith("event"))
            with open(f"{base}/{self.node}/dev") as f:
                major, minor = f.read().strip().split(":")
            self.dev = (int(major), int(minor))
        except (OSError, StopIteration, ValueError):
            pass

    def publish(self):
        """The node in pads_dir, where a game's jail sees it: made here when
        we may (root, the sim); the console's udev rule makes it otherwise.
        Returns where it is, or None."""
        if not self.node:
            return None
        path = os.path.join(self.pads_dir, self.node)
        if os.path.exists(path):
            return path
        if not self.dev or os.geteuid() != 0:
            return None
        try:
            os.makedirs(self.pads_dir, exist_ok=True)
            os.mknod(path, 0o660 | 0o020000, os.makedev(*self.dev))
            self.published = path
            return path
        except OSError:
            return None

    def write(self, typ, code, value):
        self.ui.write(typ, code, value)

    def syn(self):
        self.ui.write(EV_SYN, 0, 0)

    def button(self, sdl_button, down):
        """A real pad's button, by SDL's number. False for one the game
        doesn't get (Home, the extra buttons)."""
        if sdl_button in DPAD:
            axis, way = DPAD[sdl_button]
            self.hat[axis][way] = down
            held = [w for w, d in self.hat[axis].items() if d]
            value = held[0] if len(held) == 1 else 0
            code = ABS_HAT0X if axis == "x" else ABS_HAT0Y
            if self.abs.get(code, 0) != value:
                self.abs[code] = value
                self.write(EV_ABS, code, value)
                self.syn()
            return True
        code = BUTTONS.get(sdl_button)
        if code is None:
            return False
        if (code in self.held) == down:
            return True
        (self.held.add if down else self.held.discard)(code)
        self.write(EV_KEY, code, 1 if down else 0)
        self.syn()
        return True

    def axis(self, sdl_axis, value):
        code = AXES.get(sdl_axis)
        if code is None:
            return False
        if code in (ABS_Z, ABS_RZ):
            value = max(0, value)
        if self.abs.get(code, 0) != value:
            self.abs[code] = value
            self.write(EV_ABS, code, value)
            self.syn()
        return True

    def zero(self):
        """Everything let go, the sticks centred."""
        changed = False
        for code in sorted(self.held):
            self.write(EV_KEY, code, 0)
            changed = True
        self.held.clear()
        for code, value in list(self.abs.items()):
            if value:
                self.write(EV_ABS, code, 0)
                changed = True
        self.abs = {}
        self.hat = {"x": {}, "y": {}}
        if changed:
            self.syn()

    def read_ff(self):
        """The game's force-feedback traffic: uploads and erases answered,
        and what it asks the motors for. Returns [(strong, weak, ms)], one
        for each play (0, 0, 0 for a stop)."""
        plays = []
        try:
            events = list(self.ui.read())
        except (BlockingIOError, OSError):
            return plays
        for ev in events:
            if ev.type == EV_UINPUT and ev.code == UI_FF_UPLOAD:
                up = self.ui.begin_upload(ev.value)
                eff = up.effect
                if eff.type == FF_RUMBLE:
                    r = eff.u.ff_rumble_effect
                    self.effects[eff.id] = (r.strong_magnitude, r.weak_magnitude, eff.ff_replay.length)
                    up.retval = 0
                else:
                    up.retval = -22  # EINVAL: rumble only
                self.ui.end_upload(up)
            elif ev.type == EV_UINPUT and ev.code == UI_FF_ERASE:
                er = self.ui.begin_erase(ev.value)
                self.effects.pop(er.effect_id, None)
                er.retval = 0
                self.ui.end_erase(er)
            elif ev.type == EV_FF:
                eff = self.effects.get(ev.code)
                if eff and ev.value > 0:
                    plays.append(eff)
                else:
                    plays.append((0, 0, 0))
        return plays

    def close(self):
        if self.published:
            try:
                os.remove(self.published)
            except OSError:
                pass
        try:
            self.ui.close()
        except OSError:
            pass
