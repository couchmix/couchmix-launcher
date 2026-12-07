"""The pads a game sees: for each player slot, a uinput clone of the real
pad in it, which couchmix-input feeds with the real pad's own input, Home
taken out, while the game has the pads.

A clone has the real pad's name, bus, vendor, product and version and its
buttons and axes, so a game's SDL takes it for that pad: the same mapping,
the same type (and button pictures), the same name to show. Its phys,
"couchmix/padN", is how couchmix-input knows its own.

A game reads only clones. The jail's /dev/input is /dev/couchmix-pads,
where each clone's node is made as it appears (by the udev rule
71-couchmix-pads.rules on the console, or here when we're root, as in the
sim); real pads and keyboards aren't there at all. A clone's node there is
named for its slot, event<slot>, not the kernel's eventN: GLFW (Defold's)
numbers the pads it finds at the start by their nodes' names, in strcmp
order, and SDL by their numbers, so a game's pad index is its slot (as
the LEDs and the player numbers are, and rumble by index), while no slot
below it is empty. A clone made mid-game comes after the
others in both, whatever its slot.
The kernel's numbers follow whatever else came and went, and strcmp puts
event10 before event9. Slots are 0 to 3, one digit, so both orders agree.

Rumble a game asks for (a force-feedback upload, then play) comes back here
as a request for the real pad's motors. The uploads are answered on a
thread of their own (ForceFeedback), never behind couchmix-input's loop.
"""

import collections
from contextlib import closing
import fcntl
import os
import select
import stat
import threading

try:
    from evdev import AbsInfo, InputDevice, UInput, UInputError
except ImportError:  # the Mac's Python
    AbsInfo = InputDevice = UInput = None
    UInputError = OSError

PHYS = "couchmix/pad"
LOCAL_PHYS = "couchmix/local/pad"
PADS_DIR = "/dev/couchmix-pads"
UI_GET_SYSNAME = (2 << 30) | (64 << 16) | (ord("U") << 8) | 44
EV_SYN, EV_KEY, EV_ABS, EV_MSC, EV_FF, EV_UINPUT = 0, 1, 3, 4, 0x15, 0x0101
BTN_JOYSTICK, KEY_MAX = 0x120, 0x2FF
BTN_MODE = 0x13c
UI_FF_UPLOAD, UI_FF_ERASE = 1, 2
FF_RUMBLE = 0x50


def is_ours(phys):
    return bool(phys) and phys.startswith((PHYS, LOCAL_PHYS))


def sdl_button_codes(keys):
    """The key code of each of SDL's raw joystick buttons, in its order:
    BTN_JOYSTICK and up first, then the codes below it (SDL's Linux
    joystick driver numbers them so)."""
    keys = sorted(set(keys))
    return [k for k in keys if BTN_JOYSTICK <= k < KEY_MAX] + [k for k in keys if k < BTN_JOYSTICK]


def mode_button(node):
    """The raw joystick button for an advertised BTN_MODE."""
    if not node or InputDevice is None:
        return None
    try:
        with closing(InputDevice(f"/dev/input/{node}")) as dev:
            return sdl_button_codes(dev.capabilities().get(EV_KEY, [])).index(BTN_MODE)
    except (OSError, ValueError):
        return None


def sdl_axis_codes(axes):
    """SDL numbers evdev axes by code, skipping the digital hats."""
    hats = set()
    for first in range(16, 24, 2):
        pair = [axes[k] for k in (first, first + 1) if k in axes]
        if (os.getenv("SDL_LINUX_DIGITAL_HATS") == "1"
                or all((a.min, a.max) == (-1, 1) for a in pair)
                or all(not (a.fuzz or a.flat or a.resolution) for a in pair)):
            hats.update((first, first + 1))
    return sorted(axes.keys() - hats)


# Linux gamepad controls in SDL positional order. The d-pad uses ABS_HAT0;
# Home stays with the supervisor. Xbox 360 USB IDs use SDL's standard mapping.
DEV_KEYS = {0: 0x130, 1: 0x131, 2: 0x133, 3: 0x134, 4: 0x13a, 6: 0x13b,
            7: 0x13d, 8: 0x13e, 9: 0x136, 10: 0x137}
DEV_AXES = (0, 1, 3, 4, 2, 5)  # LX, LY, RX, RY, LT, RT


def dev_pad(slot, pads_dir, phys_prefix=PHYS):
    if UInput is None:
        raise OSError("python3-evdev is required for synthetic pads")
    axes = [(code, AbsInfo(0, -32768 if i < 4 else 0, 32767, 0, 0, 0))
            for i, code in enumerate(DEV_AXES)]
    axes += [(code, AbsInfo(0, -1, 1, 0, 0, 0)) for code in (16, 17)]
    ui = UInput({EV_KEY: [*DEV_KEYS.values(), 0x13c], EV_ABS: axes},
                name="Couchmix Dev Gamepad", vendor=0x045e, product=0x028e,
                version=0x0114, bustype=3, phys=f"{phys_prefix}{slot}", max_effects=0)
    vp = VirtualPad(slot, None, uinput=ui, pads_dir=pads_dir)
    vp.abs = {code: (0, 0) for code, _ in axes}
    vp.ranges = {code: (info.min, info.max) for code, info in axes}
    return vp


def dev_events(old, new, axes, values):
    # A full report can press Guide and A together. Feed Guide first, as a
    # physical pad pressing Guide then A would, including when the UI owns it.
    events = [(EV_KEY, BTN_MODE, int(5 in new))] if (5 in old) != (5 in new) else []
    events.extend((EV_KEY, code, int(i in new)) for i, code in DEV_KEYS.items()
                  if (i in old) != (i in new))
    for code, neg, pos in [(16, 13, 14), (17, 11, 12)]:
        value = int(pos in new) - int(neg in new)
        if value != int(pos in old) - int(neg in old):
            events.append((EV_ABS, code, value))
    events.extend((EV_ABS, code, value) for code, was, value in zip(DEV_AXES, axes, values)
                  if was != value)
    return events


class VirtualPad:
    """One slot's clone of a real pad. forward() takes what was read from
    the real pad's node; zero() lets everything go (a pause: the game sees
    nothing held while the launcher has the pads)."""

    def __init__(self, slot, source, home_button=None, uinput=None, pads_dir=PADS_DIR, phys_prefix=PHYS):
        """source: the real pad's event node (eventN). home_button: SDL's
        raw button number for its Home, whose key is never passed on."""
        self.slot = slot
        self.source = source
        self.pads_dir = pads_dir
        self.node = None
        self.dev = None
        self.published = None
        self.held = {}  # virtual output -> physical source codes still holding it
        self.abs = {}  # code -> (value now, resting value)
        self.ranges = {}
        self.raw_buttons = []
        self.raw_axes = []
        self.keymap = {}
        self.inverted = set()
        self.effects = {}  # effect id -> (strong, weak, ms)
        self.playing = None  # the effect last played, until it's stopped
        self.home = {BTN_MODE}
        self.home_down = set()
        if uinput is None:
            real = InputDevice(f"/dev/input/{source}")
            try:
                caps = real.capabilities(absinfo=True)
                info, name = real.info, real.name
            finally:
                real.close()
            caps.pop(EV_SYN, None)
            self.raw_buttons = sdl_button_codes(caps.get(EV_KEY, []))
            self.set_home(home_button)
            axes = dict(caps.get(EV_ABS, []))
            self.raw_axes = sdl_axis_codes(axes)
            for code, ai in axes.items():
                self.ranges[code] = ai.min, ai.max
                rest = 0 if ai.min < 0 < ai.max else ai.min
                self.abs[code] = (rest, rest)
            uinput = UInput(caps, name=name, vendor=info.vendor, product=info.product, version=info.version,
                            bustype=info.bustype, phys=f"{phys_prefix}{slot}", max_effects=16 if EV_FF in caps else 0)
        self.ui = uinput
        self.drop_own_handle()
        self.find_node()

    def drop_own_handle(self):
        """python-evdev's UInput opens the clone's own event node (its
        .device), which nothing here reads, and UInput.close() closes it
        before it destroys the clone. Kept, that deadlocks (seen on the
        Pi): a game's rumble upload holds the node's lock while it
        waits for us to answer, and we can't while we're closing that node,
        which waits for the lock: the kernel gives up on the upload after
        30 s, and until then couchmix-input reads no pad and the next game
        can't open its pads. Destroying the clone with nothing of ours open
        on it answers the game's waiting requests first."""
        dev = getattr(self.ui, "device", None)
        if dev is not None:
            try:
                dev.close()
            except OSError:
                pass
            self.ui.device = None

    @property
    def fd(self):
        return self.ui.fd

    @property
    def path(self):
        """Its node where the game looks: event<slot> in pads_dir."""
        return os.path.join(self.pads_dir, f"event{self.slot}")

    def is_ours(self, path):
        """path is a node of this clone's device (not one left by the
        slot's last clone, nor the next one's)."""
        try:
            st = os.lstat(path)
        except OSError:
            return False
        return bool(self.dev) and stat.S_ISCHR(st.st_mode) and st.st_rdev == os.makedev(*self.dev)

    def find_node(self):
        buf = bytearray(64)
        try:
            fcntl.ioctl(self.ui.fd, UI_GET_SYSNAME, buf)
        except (OSError, TypeError):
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
        """The node in pads_dir, event<slot>, where a game's jail sees it:
        made here when we may (root, the sim), over one the slot's last
        clone left; the console's udev rule makes it otherwise
        (couchmix-pad-node). Returns where it is, or None."""
        if not self.node:
            return None
        path = self.path
        if self.is_ours(path):
            return path
        if not self.dev or os.geteuid() != 0:
            return None
        try:
            os.makedirs(self.pads_dir, exist_ok=True)
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            os.mknod(path, 0o660 | 0o020000, os.makedev(*self.dev))
            self.published = path
            return path
        except OSError:
            return None

    def set_home(self, button):
        home = {BTN_MODE}
        if button is not None and 0 <= button < len(self.raw_buttons):
            home.add(self.raw_buttons[button])
        if home != self.home and self.held:
            self.zero()  # an already-forwarded button could now be Home
        self.home = home
        self.home_down.intersection_update(home)

    def set_remap(self, remap, buttons, axes):
        """Resolve positional names against this model's physical codes. Apply
        custom sources first; toggles supply the default for other face keys."""
        swaps = {}
        if remap.get("swap_face_ab"):
            swaps.update(a="b", b="a")
        if remap.get("swap_face_xy"):
            swaps.update(x="y", y="x")
        swaps.update(remap.get("buttons", {}))
        keymap = {buttons[src]: buttons[dst] for src, dst in swaps.items()
                  if src != dst and src in buttons and dst in buttons
                  and buttons[src] not in self.home and buttons[dst] not in self.home}
        inverted = {axes[a] for a in ("ly", "ry") if a in axes and remap.get("invert_" + a)}
        for code in axes.values():  # the center of an unsigned stick is not its minimum
            low, high = self.ranges[code]
            center = (low + high + 1) // 2
            self.abs[code] = self.abs[code][0], center
        if self.keymap != keymap or self.inverted != inverted:
            self.zero()  # release old destinations before changing a live table
            self.keymap, self.inverted = keymap, inverted

    def forward(self, events, enabled=True, chord=False):
        """The real pad's events, (type, code, value), as read: keys and
        axes passed on (not Home), reports closed as the real pad closes
        them."""
        pending = False
        for typ, code, value in events:
            if typ == EV_KEY:
                if code in self.home:
                    (self.home_down.add if value else self.home_down.discard)(code)
                    continue
                if not enabled:
                    continue
                src, code = code, self.keymap.get(code, code)
                sources = self.held.get(code)
                if value == 1:
                    if chord and self.home_down:
                        continue
                    if sources:
                        sources.add(src)
                        continue
                    self.held[code] = {src}
                elif not sources or src not in sources:
                    continue  # also drops repeats/releases for suppressed keys
                elif not value:
                    sources.remove(src)
                    if sources:
                        continue
                    del self.held[code]
            elif not enabled:
                continue
            elif typ == EV_ABS:
                if code not in self.abs:
                    continue
                if code in self.inverted and value != self.abs[code][1]:
                    low, high = self.ranges[code]
                    value = low + high - value
                self.abs[code] = (value, self.abs[code][1])
            elif typ == EV_SYN:
                if pending and code == 0:  # SYN_REPORT
                    self.ui.write(EV_SYN, 0, 0)
                    pending = False
                continue
            elif typ != EV_MSC:
                continue
            self.ui.write(typ, code, value)
            pending = True
        if pending:
            self.ui.write(EV_SYN, 0, 0)

    def zero(self):
        """Everything let go, every axis at rest."""
        changed = False
        for code in sorted(self.held):
            self.ui.write(EV_KEY, code, 0)
            changed = True
        self.held.clear()
        for code, (value, rest) in sorted(self.abs.items()):
            if value != rest:
                self.ui.write(EV_ABS, code, rest)
                self.abs[code] = (rest, rest)
                changed = True
        if changed:
            self.ui.write(EV_SYN, 0, 0)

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
                try:
                    up = self.ui.begin_upload(ev.value)
                    eff = up.effect
                    if eff.type == FF_RUMBLE:
                        r = eff.u.ff_rumble_effect
                        self.effects[eff.id] = (r.strong_magnitude, r.weak_magnitude, eff.ff_replay.length)
                        up.retval = 0
                    else:
                        up.retval = -22  # EINVAL: rumble only
                    self.ui.end_upload(up)
                except OSError:
                    continue
            elif ev.type == EV_UINPUT and ev.code == UI_FF_ERASE:
                try:
                    er = self.ui.begin_erase(ev.value)
                    if self.effects.pop(er.effect_id, None) is not None and er.effect_id == self.playing:
                        plays.append((0, 0, 0))  # erased while it plays (the game let go of the pad): stop
                        self.playing = None
                    er.retval = 0
                    self.ui.end_erase(er)
                except OSError:
                    continue
            elif ev.type == EV_FF:
                eff = self.effects.get(ev.code)
                plays.append(eff if eff and ev.value > 0 else (0, 0, 0))
                self.playing = ev.code if eff and ev.value > 0 else None
        return plays

    def close(self):
        """After ForceFeedback.remove, which keeps its thread off it."""
        if self.published and self.is_ours(self.published):  # not the slot's next clone's
            try:
                os.remove(self.published)
            except OSError:
                pass
        try:
            self.ui.close()
        except OSError:
            pass


class ForceFeedback:
    """The clones' force-feedback traffic (read_ff), on a thread of its own.

    A game's upload waits in the kernel until it's answered: the thread
    that made it (SDL's rumble is the game's main thread's) and the clone
    node's lock, which the game's own reads of the pad wait on (GLFW's
    EVIOCGABS after each report). Answered from couchmix-input's loop, an
    upload waited behind whatever the loop was doing, a pad plugged in
    (SDL opening it, a clone made) up to 133 ms in the sim, and so did the
    game. Here it's answered as it comes; what the game plays goes back
    to the loop for the real pad's motors: when `fd` is readable, take
    plays().

    add() a clone as it's made; remove() it before closing it, which waits
    until the thread is done with it."""

    def __init__(self):
        self.lock = threading.Condition()
        self.pads = {}  # fd -> VirtualPad
        self.gen = self.seen = 0  # pads changed; the change the thread has taken up
        self.played = collections.deque()  # (VirtualPad, [(strong, weak, ms)])
        self.closed = False
        self.poke_r, self.poke_w = os.pipe()  # the thread's: the pads changed
        self.fd, self.ready_w = os.pipe()  # the loop's: plays to take
        for fd in (self.poke_r, self.poke_w, self.fd, self.ready_w):
            os.set_blocking(fd, False)
        self.thread = threading.Thread(target=self.run, daemon=True, name="force-feedback")
        self.thread.start()

    @staticmethod
    def poke(fd):
        try:
            os.write(fd, b"x")
        except BlockingIOError:  # one is waiting already
            pass

    @staticmethod
    def drain(fd):
        try:
            while os.read(fd, 512):
                pass
        except BlockingIOError:
            pass

    def add(self, vp):
        with self.lock:
            self.pads[vp.fd] = vp
            self.gen += 1
        self.poke(self.poke_w)

    def remove(self, vp, timeout=2.0):
        """vp left alone from now: the thread has let it go."""
        with self.lock:
            if self.pads.get(vp.fd) is vp:
                del self.pads[vp.fd]
            self.gen += 1
            gen = self.gen
        self.poke(self.poke_w)
        with self.lock:
            self.lock.wait_for(lambda: self.seen >= gen or self.closed, timeout)

    def plays(self):
        """What the games played since the last look: [(VirtualPad, plays)]."""
        self.drain(self.fd)
        with self.lock:
            got = list(self.played)
            self.played.clear()
        return got

    def run(self):
        bad = set()  # fds poll says are broken, till the pads change
        try:
            while True:
                with self.lock:
                    if self.closed:
                        return
                    if self.seen != self.gen:
                        bad = set()
                    pads, self.seen = dict(self.pads), self.gen
                    self.lock.notify_all()
                poller = select.poll()
                poller.register(self.poke_r, select.POLLIN)
                for fd in pads:
                    if fd not in bad:
                        try:
                            poller.register(fd, select.POLLIN)
                        except (OSError, ValueError):
                            bad.add(fd)
                for fd, ev in poller.poll():
                    if fd == self.poke_r:
                        self.drain(fd)
                    elif ev & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
                        bad.add(fd)
                    else:
                        vp = pads[fd]
                        try:
                            plays = vp.read_ff()
                        except OSError:
                            bad.add(fd)
                            continue
                        if plays:
                            with self.lock:
                                self.played.append((vp, plays))
                            self.poke(self.ready_w)
        finally:
            with self.lock:
                self.closed = True
                self.lock.notify_all()

    def close(self):
        with self.lock:
            self.closed = True
            self.lock.notify_all()
        try:
            self.poke(self.poke_w)
        except OSError:
            pass
        self.thread.join(2.0)
        if not self.thread.is_alive():
            for fd in (self.poke_r, self.poke_w, self.fd, self.ready_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
