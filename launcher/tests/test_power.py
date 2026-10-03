"""The power button's scan opens the button's node and no other: closing an
evdev node waits out an RCU grace period, and the scan runs on the GUI
thread. Needs PySide6: in the sim, from the repo root,

  docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest -v tests.test_power
"""

import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from PySide6.QtCore import QCoreApplication
except ImportError:
    QCoreApplication = None
else:
    from couchmix_launcher import power

EV_KEY, KEY_POWER = 1, 116


class FakeDev:
    """An evdev InputDevice that records what was opened and closed."""

    def __init__(self, path, world):
        self.path, self.world = path, world
        world.opened.append(path)
        self.name, self.keys = world.devices[path]
        self.fd = os.open(os.devnull, os.O_RDONLY)

    def capabilities(self):
        return {EV_KEY: self.keys}

    def close(self):
        self.world.closed.append(self.path)
        os.close(self.fd)


@unittest.skipIf(QCoreApplication is None, "needs PySide6")
class PowerScanTest(unittest.TestCase):
    def setUp(self):
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.devices = {}
        self.opened, self.closed = [], []
        sys_input = os.path.join(self.tmp, "sys")
        for p in [mock.patch.object(power, "SYS_INPUT", sys_input),
                  mock.patch.object(power, "INPUT_DIR", os.path.join(self.tmp, "dev")),
                  mock.patch.object(power, "list_devices", lambda: sorted(self.devices)),
                  mock.patch.object(power, "InputDevice", lambda path: FakeDev(path, self)),
                  mock.patch.object(power, "ecodes", types.SimpleNamespace(EV_KEY=EV_KEY, KEY_POWER=KEY_POWER)),
                  mock.patch.object(power.subprocess, "Popen", side_effect=OSError)]:
            p.start()
            self.addCleanup(p.stop)

    def add(self, node, name, keys=()):
        path = "/dev/input/" + node
        self.devices[path] = (name, list(keys))
        d = os.path.join(self.tmp, "sys", node, "device")
        os.makedirs(d)
        with open(os.path.join(d, "name"), "w") as f:
            f.write(name + "\n")
        return path

    def test_opens_only_the_button(self):
        button = self.add("event0", "pwr_button", [KEY_POWER])
        self.add("event1", "vc4-hdmi-0", [1, 2])
        self.add("event2", "Microsoft X-Box 360 pad", [304, 305])
        pb = power.PowerButton(lambda: None)
        self.assertEqual(self.opened, [button])
        self.assertEqual(list(pb.devs), [button])
        # Pads coming and going rescan; nothing is opened again.
        self.add("event3", "8BitDo Ultimate 2C Wireless Controller", [304])
        pb.rescan()
        pb.rescan()
        self.assertEqual(self.opened, [button])
        self.assertEqual(self.closed, [])

    def test_a_namesake_without_the_key_is_let_go(self):
        fake = self.add("event0", "pwr_button", [1])
        pb = power.PowerButton(lambda: None)
        self.assertEqual(self.opened, [fake])
        self.assertEqual(self.closed, [fake])
        self.assertEqual(pb.devs, {})

    def test_a_node_gone_before_its_name_is_read(self):
        self.devices["/dev/input/event7"] = ("pwr_button", [KEY_POWER])  # no sysfs entry
        pb = power.PowerButton(lambda: None)
        self.assertEqual(self.opened, [])
        self.assertEqual(pb.devs, {})


if __name__ == "__main__":
    unittest.main()
