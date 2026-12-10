"""The power button's scan opens the button's node and no other: closing an
evdev node waits out an RCU grace period, and the scan runs on the GUI
thread. Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_power
"""

import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from couchmix_launcher import power

try:
    from PySide6.QtCore import QCoreApplication
except ImportError:
    QCoreApplication = None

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
        if self.fd is not None:
            self.world.closed.append(self.path)
            os.close(self.fd)
            self.fd = None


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

    def add(self, node, name, keys=(), bus="0019", phys="platform/input0"):
        path = "/dev/input/" + node
        self.devices[path] = (name, list(keys))
        d = os.path.join(self.tmp, "sys", node, "device")
        os.makedirs(d)
        with open(os.path.join(d, "name"), "w") as f:
            f.write(name + "\n")
        Path(d, "id").mkdir()
        Path(d, "id/bustype").write_text(bus)
        Path(d, "phys").write_text(phys)
        cap = Path(d, "capabilities")
        cap.mkdir()
        bits = sum(1 << k for k in keys)
        words = [f"{bits >> i & ((1 << 64) - 1):x}" for i in range(0, bits.bit_length(), 64)]
        (cap / "key").write_text(" ".join(reversed(words)))
        return path

    def watch(self, on_press=lambda: None):
        pb = power.PowerButton(on_press)
        self.addCleanup(pb.close)
        return pb

    def test_opens_only_the_button(self):
        button = self.add("event0", "pwr_button", [KEY_POWER])
        self.add("event1", "vc4-hdmi-0", [1, 2])
        self.add("event2", "Microsoft X-Box 360 pad", [304, 305])
        pb = self.watch()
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
        pb = self.watch()
        self.assertEqual(self.opened, [fake])
        self.assertEqual(self.closed, [fake])
        self.assertEqual(pb.devs, {})

    def test_a_node_gone_before_its_name_is_read(self):
        self.devices["/dev/input/event7"] = ("pwr_button", [KEY_POWER])  # no sysfs entry
        pb = self.watch()
        self.assertEqual(self.opened, [])
        self.assertEqual(pb.devs, {})

    def test_rock5c_rk805_pwrkey_is_watched(self):
        self.add("event0", "rk3588-es8316 Headphones", [2])
        self.add("event1", "Microsoft X-Box 360 pad", [KEY_POWER, 304])
        button = self.add("event2", "rk805 pwrkey", [KEY_POWER])
        pb = self.watch()
        self.assertEqual(self.opened, [button])
        self.assertEqual(list(pb.devs), [button])
        pb.close()
        self.assertEqual(self.closed, [button])

    def test_acpi_and_dedicated_power_inputs_skip_keyboards_and_pads(self):
        acpi = self.add("event0", "Power Button", [KEY_POWER])
        dedicated = self.add("event1", "gpio-keys", [KEY_POWER])
        self.add("event2", "USB Keyboard", [KEY_POWER, 30])
        self.add("event3", "Gamepad", [KEY_POWER, 304])
        self.add("event4", "TV Remote", [KEY_POWER], bus="001e")
        self.add("event5", "Media Keys", [KEY_POWER], bus="0003")
        self.add("event6", "Wireless Remote", [KEY_POWER], bus="0005")
        self.add("event7", "vc4-hdmi-0", [KEY_POWER])
        self.add("event8", "Media Receiver", [KEY_POWER], phys="platform/cec/input0")
        watcher = self.watch()
        self.assertEqual(set(watcher.devs), {acpi})
        watcher.set_names([])
        self.assertEqual(set(watcher.devs), {acpi, dedicated})
        watcher.set_names(["Power Button"])
        self.assertEqual(set(watcher.devs), {acpi})

    def test_profile_name_from_service(self):
        custom = self.add("event0", "Board button panel", [KEY_POWER, 30])
        watcher = self.watch()
        self.assertEqual(self.opened, [])
        watcher.set_names(["Board button panel"])
        self.assertEqual(list(watcher.devs), [custom])

    def test_missing_evdev_does_not_spawn_inhibitor(self):
        with mock.patch.object(power, "load_evdev", return_value=False), \
                mock.patch.object(power.subprocess, "Popen") as popen:
            pb = power.PowerButton(lambda: None)
            popen.assert_not_called()
            pb.close()


@unittest.skipIf(QCoreApplication is None, "needs PySide6")
class ImportTest(unittest.TestCase):
    def test_the_launcher_starts_without_evdev(self):
        """python3-evdev imports asyncio: with it, 0.13 s of the launcher's
        cold start at boot, before its first frame. It's imported once the
        first frame is up, when the button is watched."""
        code = "import sys, couchmix_launcher.app; print(sorted({'evdev', 'asyncio'} & set(sys.modules)))"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                             cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "[]")


class PowerLifecycleTest(unittest.TestCase):
    def test_power_button_checks_evdev_before_inhibitor_passes_timer_context_and_closes(self):
        # With evdev present and fake Qt watcher/notifier/timer/inhibitor.
        single_shots = []

        class FakeTimer:
            @staticmethod
            def singleShot(ms, *args):
                single_shots.append((ms, args))

        class FakeSig:
            def __init__(self):
                self.fns = []

            def connect(self, fn):
                self.fns.append(fn)

            def disconnect(self, fn=None):
                self.fns.clear()

        class FakeWatcher:
            def __init__(self, _parent=None):
                self.paths = []
                self.directoryChanged = FakeSig()
                self.deleted = False

            def addPath(self, p):
                self.paths.append(p)

            def directories(self):
                return list(self.paths)

            def removePaths(self, paths):
                for p in paths:
                    if p in self.paths:
                        self.paths.remove(p)

            def deleteLater(self):
                self.deleted = True

        class FakeNotifier:
            Type = types.SimpleNamespace(Read=1)

            def __init__(self, fd, _t, _parent=None):
                self.fd = fd
                self.activated = FakeSig()
                self.enabled = True
                self.deleted = False

            def setEnabled(self, on):
                self.enabled = on

            def deleteLater(self):
                self.deleted = True

        closed_devs = []

        class FakeInputDev:
            def __init__(self, path):
                self.path = path
                self.name = "pwr_button"
                self.fd = 42

            def capabilities(self):
                return {1: [116]}

            def close(self):
                closed_devs.append(self.path)

        fake_stdin = io.BytesIO()
        fake_proc = mock.MagicMock()
        fake_proc.stdin = fake_stdin
        fake_proc.poll.return_value = None

        tmp = tempfile.mkdtemp(prefix="pwr-close-")
        self.addCleanup(shutil.rmtree, tmp, True)
        sys_dir = os.path.join(tmp, "sys", "event0", "device")
        os.makedirs(sys_dir)
        with open(os.path.join(sys_dir, "name"), "w", encoding="utf-8") as f:
            f.write("pwr_button\n")

        with mock.patch.object(power, "load_evdev", return_value=True), \
                mock.patch.object(power, "SYS_INPUT", os.path.join(tmp, "sys")), \
                mock.patch.object(power, "INPUT_DIR", tmp), \
                mock.patch.object(power, "list_devices", return_value=["/dev/input/event0"]), \
                mock.patch.object(power, "InputDevice", FakeInputDev), \
                mock.patch.object(power, "ecodes", types.SimpleNamespace(EV_KEY=1, KEY_POWER=116)), \
                mock.patch.object(power, "QFileSystemWatcher", FakeWatcher), \
                mock.patch.object(power, "QSocketNotifier", FakeNotifier), \
                mock.patch.object(power, "QTimer", FakeTimer), \
                mock.patch.object(power.subprocess, "Popen", return_value=fake_proc) as popen:
            pb = power.PowerButton(lambda: None)
            popen.assert_called_once()
            pb.changed(tmp)
            self.assertEqual([ms for ms, _ in single_shots], list(power.RESCAN_AFTER_MS))
            for _ms, args in single_shots:
                self.assertIs(args[0], pb)
                self.assertEqual(args[1], pb.rescan)

            watcher = pb.watcher
            notifier = pb.devs["/dev/input/event0"][1]
            pb.close()
            self.assertTrue(pb.closed)
            self.assertTrue(fake_stdin.closed)
            fake_proc.terminate.assert_called_once()
            fake_proc.wait.assert_called_once()
            self.assertEqual(closed_devs, ["/dev/input/event0"])
            self.assertFalse(notifier.enabled)
            self.assertTrue(notifier.deleted)
            self.assertTrue(watcher.deleted)

if __name__ == "__main__":
    unittest.main()
