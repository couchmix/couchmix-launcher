"""Exercise the live installer's actual Qt surface with controller presses."""

import os
import tempfile
import unittest

from driver import Driver, qt


@unittest.skipIf(qt is None, "needs PySide6")
class InstallSurface(Driver, unittest.TestCase):
    def test_can_inspect_and_cancel_wipe_from_the_usb_screen(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.tmp = work.name
        self.sock = os.path.join(self.tmp, "supervisor.sock")
        self.launcher()
        self.sup_msg({"reply_to": "status", "ok": True, "state": "idle"})
        self.backend.wrap(self.la.on_system)({"event": "install_status", "installer": {
            "available": True, "phase": "ready", "disks": [
                {"path": "/dev/nvme0n1", "id": "nvme1", "size": 256_000_000_000, "model": "System SSD"}]}})
        page = self.item("installDiskPage")
        self.assertTrue(self.pump(lambda: self.drawn(page)))
        self.assertEqual(self.item("installDiskTitle").property("text"), "Install Couchmix")
        self.tap("a")
        dialog = self.la.dialog_view()
        self.assertEqual((dialog["focus"], dialog["yes"]), ("no", "Erase and install"))
        self.assertIn("System SSD", dialog["title"])
        self.tap("a")
        self.tap("down")
        self.tap("a")
        self.assertEqual(self.la.screen, "home")
        self.assertEqual(self.qml_warnings(), [])
