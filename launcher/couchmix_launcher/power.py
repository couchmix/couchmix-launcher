"""The console's power button opens the power menu while the launcher runs
(Restart, Shut down, Cancel).

logind powers off on a press unless someone holds a handle-power-key
inhibitor. The launcher holds one through systemd-inhibit, whose child
(cat) lives as long as its stdin pipe: if the launcher dies, the pipe
closes, the inhibitor goes, and the button shuts down again. A long press is
a hardware power-off in the Pi's power chip and never reaches us.

The button's evdev node is watched with a socket notifier and /dev/input
with inotify (QFileSystemWatcher), so nothing polls: the launcher stays
asleep until something happens. Without python3-evdev it does nothing.

A scan finds the button by the names in sysfs and opens only that node.
Closing an evdev node waits out an RCU grace period, 10-25 ms each on the
Pi 5, and this runs on the GUI thread: opening and closing every input
device three times after each pad came or went held the GUI thread for
100-200 ms a scan, long enough to delay the Home menu by half a second.
"""

import os
import subprocess

try:
    from PySide6.QtCore import QFileSystemWatcher, QObject, QSocketNotifier, QTimer
except ImportError:  # the logic tests run without Qt
    class QObject:
        def __init__(self, parent=None):
            pass

    QFileSystemWatcher = QSocketNotifier = QTimer = None

POWER_BUTTONS = ("pwr_button", "rk805 pwrkey", "Power Button")  # legacy services
# Linux input-event-codes.h. The QWERTY letter rows occupy disjoint ranges.
LETTERS = {*range(16, 26), *range(30, 39), *range(44, 51)}
INPUT_DIR = "/dev/input"
SYS_INPUT = "/sys/class/input"
# After /dev/input changes: a new node's permissions come a moment later
# (udev, or the sim's stand-in for it).
RESCAN_AFTER_MS = (200, 1000, 3000)

# python3-evdev, imported when the button is first watched (load_evdev):
# it imports asyncio, 0.13 s of the launcher's cold start at boot. The
# launcher watches the button once its first frame is up.
InputDevice = ecodes = list_devices = None


def load_evdev():
    """True once python3-evdev is here (the tests put stand-ins in its place)."""
    global InputDevice, ecodes, list_devices
    if InputDevice is None:
        try:
            from evdev import InputDevice, ecodes, list_devices  # noqa: F811
        except ImportError:
            return False
    return True


def sys_name(path):
    """An event node's device name, read from sysfs without opening the
    node; None if it's gone."""
    try:
        with open(os.path.join(SYS_INPUT, os.path.basename(path), "device", "name")) as f:
            return f.read().strip()
    except OSError:
        return None


def dedicated_keys(keys):
    return 116 in keys and not LETTERS.intersection(keys) and not any(256 <= key <= 337 for key in keys)


def sys_power_keys(path):
    """Recognize an unlisted chassis switch on a profile without named buttons."""
    device = os.path.join(SYS_INPUT, os.path.basename(path), "device")
    try:
        with open(os.path.join(device, "id/bustype")) as f:
            # Linux input BUS_ISAPNP, ISA, I2C, HOST, SPI. Excludes USB/BT
            # consumer controls, virtual devices and CEC TV remotes.
            if int(f.read(), 16) not in (0x02, 0x10, 0x18, 0x19, 0x1c):
                return False
        with open(os.path.join(device, "phys")) as f:
            identity = (f.read() + " " + (sys_name(path) or "")).lower()
        if "cec" in identity or "hdmi" in identity:
            return False
        # sysfs prints high words first without leading zeros in each word.
        with open(os.path.join(device, "capabilities/key")) as f:
            words = [int(word, 16) for word in f.read().split()]
    except (OSError, ValueError):
        return False
    keys = [i * 64 + bit for i, word in enumerate(reversed(words))
            for bit in range(word.bit_length()) if word & (1 << bit)]
    return dedicated_keys(keys)


class PowerButton(QObject):
    def __init__(self, on_press, parent=None, names=POWER_BUTTONS):
        super().__init__(parent)
        self.names = tuple(names)
        self.on_press = on_press
        self.inhibitor = None
        self.watcher = None
        self.devs = {}  # path -> (InputDevice, QSocketNotifier)
        self.closed = False
        if not load_evdev():
            return
        try:
            self.inhibitor = subprocess.Popen(
                ["systemd-inhibit", "--what=handle-power-key", "--who=Couchmix Launcher",
                 "--why=The power button opens the console's power menu", "--mode=block", "cat"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
        self.watcher = QFileSystemWatcher(self)
        if os.path.isdir(INPUT_DIR):
            self.watcher.addPath(INPUT_DIR)
        self.watcher.directoryChanged.connect(self.changed)
        self.rescan()

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.watcher is not None:
            try:
                self.watcher.directoryChanged.disconnect(self.changed)
            except (RuntimeError, TypeError):
                pass
            dirs = list(self.watcher.directories())
            if dirs:
                self.watcher.removePaths(dirs)
            self.watcher.deleteLater()
            self.watcher = None
        for path in list(self.devs):
            self.unwatch(path)
        if self.inhibitor is not None:
            inh, self.inhibitor = self.inhibitor, None
            if inh.stdin is not None:
                try:
                    inh.stdin.close()
                except OSError:
                    pass
            try:
                if inh.poll() is None:
                    inh.terminate()
                inh.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    inh.kill()
                    inh.wait(timeout=0.5)
                except OSError:
                    pass
            except OSError:
                pass

    def changed(self, _path):
        if self.closed:
            return
        for ms in RESCAN_AFTER_MS:
            QTimer.singleShot(ms, self, self.rescan)

    def set_names(self, names):
        if tuple(names) != self.names:
            self.names = tuple(names)
            for path in list(self.devs):
                self.unwatch(path)
            if self.watcher:
                self.rescan()

    def unwatch(self, path):
        d, n = self.devs.pop(path)
        n.setEnabled(False)
        try:
            n.activated.disconnect()
        except (RuntimeError, TypeError):
            pass
        n.deleteLater()
        try:
            d.close()
        except OSError:
            pass

    def rescan(self):
        if self.closed:
            return
        try:
            paths = list_devices()
        except OSError:
            return
        for path in paths:
            if path in self.devs:
                continue
            if self.names and sys_name(path) not in self.names:
                continue
            if not self.names and not sys_power_keys(path):
                continue
            try:
                d = InputDevice(path)
            except OSError:
                continue
            try:
                keys = d.capabilities().get(ecodes.EV_KEY, [])
                ok = ecodes.KEY_POWER in keys and (d.name in self.names if self.names else dedicated_keys(keys))
            except OSError:
                ok = False
            if not ok:
                d.close()
                continue
            n = QSocketNotifier(d.fd, QSocketNotifier.Type.Read, self)
            n.activated.connect(lambda *_a, p=path: self.read(p))
            self.devs[path] = (d, n)

    def read(self, path):
        if self.closed or path not in self.devs:
            return
        d, _ = self.devs[path]
        hit = False
        try:
            while (ev := d.read_one()) is not None:
                if ev.type == ecodes.EV_KEY and ev.code == ecodes.KEY_POWER and ev.value == 1:
                    hit = True
        except BlockingIOError:
            pass
        except OSError:  # unplugged
            self.unwatch(path)
        if hit:
            self.on_press()
