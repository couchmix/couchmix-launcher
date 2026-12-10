"""Exercise the live installer's actual Qt surface with controller presses."""

import os
import tempfile
import unittest

from driver import Driver, qt


@unittest.skipIf(qt is None, "needs PySide6")
class InstallSurface(Driver, unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.tmp = work.name
        self.sock = os.path.join(self.tmp, "supervisor.sock")
        self.launcher()
        self.sup_msg({"reply_to": "status", "ok": True, "state": "idle"})

    def test_can_inspect_and_cancel_wipe_from_the_usb_screen(self):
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

    def test_both_disks_and_the_hardware_warning_fit_on_tv(self):
        summary = "The console has 7528 MiB of usable RAM after firmware and graphics reservations."
        self.backend.wrap(self.la.on_system)({
            "event": "system",
            "device": {"hardware_warnings": [{"summary": summary}]},
            "installer": {"available": True, "phase": "ready", "disks": [
                {"path": "/dev/nvme0n1", "id": "nvme1", "size": 256_000_000_000, "model": "System SSD", "repair": True},
                {"path": "/dev/sda", "id": "sata1", "size": 128_000_000_000, "model": "Second SSD"}]}})
        page = self.item("installDiskPage")
        for width, height in ((1920, 1080), (1280, 720)):
            with self.subTest(width=width):
                self.view.resize(width, height)
                self.draw()
                items = self.drawn(page)
                words = {it.property("text") for it, _ in items if isinstance(it.property("text"), str)}
                for button in ("Choose drive", "Install Couchmix to this PC", "Repair Couchmix (keeps games, saves & settings)", "Try from USB"):
                    self.assertIn(button, words)
                self.assertIn(summary, self.item("installDiskLine").property("text"))
                for it, (left, top, right, bottom) in items:
                    self.assertTrue(left >= 0 and top >= 0 and right <= width and bottom <= height,
                                    (it.objectName(), left, top, right, bottom))
        self.tap("right")
        self.assertIn("Second SSD", self.la.install_view()["drive"])
        self.assertEqual(self.qml_warnings(), [])

    def test_connection_error_remains_visible_after_poll(self):
        disk = {"path": "/dev/nvme0n1", "id": "nvme1", "size": 256_000_000_000, "model": "System SSD"}
        status = {"available": True, "phase": "ready", "disks": [disk]}
        send = self.backend.wrap(self.la.on_system)
        send({"event": "system", "installer": status})
        send({"reply_to": "install_start", "ok": False, "error": "Drive is busy."})
        send({"event": "system", "installer": status})
        self.draw()
        self.assertEqual(self.item("installDiskLine").property("text"), "Drive is busy.")
