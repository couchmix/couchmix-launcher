"""Controller actions at the live installer."""

from test_console_network import NetBase, network


SSD = {"path": "/dev/nvme0n1", "id": "nvme-1", "model": "System SSD", "size": 256_000_000_000}
SECOND = {"path": "/dev/sda", "id": "ata-2", "model": "Second SSD", "size": 500_000_000_000}


class LiveInstaller(NetBase):
    def status(self, disks=(SSD,), phase="ready", **fields):
        self.c.on_system({"reply_to": "install_status", "ok": True, "installer": {
            "available": bool(disks), "disks": list(disks), "phase": phase, **fields}})

    def test_install_requires_explicit_wipe_and_current_disk_identity(self):
        c = self.connect()
        self.status([SSD, SECOND])
        self.assertEqual(c.screen, "install")
        self.assertTrue(c.pair_wanted())
        self.press("right", "down", "confirm")
        self.assertIn("Second SSD", c.confirm["name"])
        self.assertEqual(c.dialog_focus(), "no")
        self.press("confirm")
        self.assertIsNone(self.system.last("install_start"))
        self.press("confirm", "left", "confirm")
        self.assertEqual(self.system.last("install_start"),
                         {"cmd": "install_start", "target": SECOND["path"], "id": SECOND["id"], "confirm": True})
        self.assertEqual(c.install_view()["buttons"], [])

    def test_drive_replaced_at_same_path_cancels_confirmation(self):
        c = self.connect()
        self.status()
        self.press("confirm", "left")
        self.status([dict(SSD, id="replacement")])
        self.assertIsNone(c.confirm)
        self.press("confirm", "confirm")
        self.assertIsNone(self.system.last("install_start"))

    def test_hardware_warning_before_info_or_erasing_a_drive(self):
        c = self.connect()
        for status in ("unsupported", "degraded"):
            warning = {"summary": "This GPU lacks Vulkan 1.3."}
            c.on_system({"event": "system", "device": {"hardware_warnings": [warning]},
                         "installer": {"available": True, "disks": [SSD], "phase": "ready"}})
            view = c.install_view()
            self.assertIn(warning["summary"], view["line"])
            self.assertIn("Settings → About", view["line"])
            self.assertEqual(view["buttons"], ["Install Couchmix to this PC", "Try from USB"])
        self.press("confirm")
        self.assertEqual(c.dialog_focus(), "no")
        self.press("confirm", "down", "confirm")
        self.assertTrue(c.try_usb)
        self.assertIsNone(self.system.last("install_start"))

    def test_try_usb_continues_setup_and_ignores_later_disk_updates(self):
        c = self.connect()
        self.status()
        self.sys(setup=True)
        self.assertEqual(c.screen, "install")
        self.press("down", "confirm")
        self.assertEqual(c.screen, "pairing")
        self.status()
        self.assertEqual(c.screen, "pairing")
        self.assertIsNone(self.system.last("install_start"))

    def test_progress_and_restart_use_system_service(self):
        c = self.connect()
        self.status(phase="installing", progress=52, message="Copying the operating system")
        self.assertEqual((c.install_view()["progress"], c.install_view()["buttons"]), (52, []))
        self.status([], phase="done")
        self.assertIn("shut down", c.install_view()["line"].lower())
        self.assertEqual(c.install_view()["buttons"], ["Shut down"])
        self.press("confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "poweroff"})

    def test_disk_unavailable_dismisses_installer(self):
        c = self.connect()
        self.status()
        self.press("confirm")
        self.status([])
        self.assertNotEqual(c.screen, "install")
        self.assertIsNone(c.confirm)
        self.assertIsNone(self.system.last("install_start"))

    def test_repair_requires_the_selected_existing_layout(self):
        c = self.connect()
        self.status([dict(SSD, repair=True), SECOND])
        self.assertIn("Repair Couchmix (keeps games, saves & settings)", c.install_view()["buttons"])
        self.press("right")
        self.assertEqual(c.install_view()["buttons"], ["Choose drive", "Install Couchmix to this PC", "Try from USB"])
        self.press("left", "down", "confirm")
        self.assertEqual(c.dialog_focus(), "no")
        self.assertIn("preserved", c.dialog_view()["body"])
        self.press("left", "confirm")
        self.assertEqual(self.system.last("install_start"), {"cmd": "install_start", "target": SSD["path"],
                                                             "id": SSD["id"], "repair": True, "confirm": True})

    def test_disconnect_and_rejection_leave_install_retryable_across_ready_polls(self):
        c = self.connect()
        self.status()
        self.press("confirm", "left", "confirm")
        self.assertTrue(c.install_submitted)
        c.on_system_down()
        self.assertFalse(c.install_submitted)
        self.status()
        self.assertIn("interrupted", c.install_view()["line"])
        self.assertIn("Install Couchmix to this PC", c.install_view()["buttons"])
        self.press("confirm", "left", "confirm")
        c.on_system({"reply_to": "install_start", "ok": False, "error": "Drive is busy."})
        self.status()
        self.assertEqual(c.install_view()["line"], "Drive is busy.")
        self.press("confirm", "left", "confirm")
        self.status(phase="installing", message="Writing the operating system")
        self.assertEqual(c.install_view()["line"], "Writing the operating system")

    def test_install_keeps_display_awake_and_ignores_physical_power(self):
        c = self.connect()
        self.sys()
        self.status()
        self.press("confirm", "left", "confirm")
        self.assertFalse(c.idle_applies())
        c.power_pressed("button")
        self.assertFalse(c.power_menu)
        self.status(phase="installing", progress=12)
        self.assertFalse(c.idle_applies())
        c.power_pressed("key")
        self.assertFalse(c.power_menu)
        self.advance(600)
        self.assertEqual(c.sleep, "awake")
        self.status(phase="done", progress=100)
        self.assertTrue(c.idle_applies())

    def test_starts_with_pairing_when_no_controller_is_connected(self):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": []})
        c.on_input({"event": "pads", "pads": []})
        self.bt.up = True
        c.on_bt_up()
        self.sys(network(in_use=None), setup=True, tv="lg-1080p")
        self.status()
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(c.pairing_view()["done"], "Next")
        # Periodic installer polls must not pull the player off pairing.
        self.status()
        self.assertEqual(c.screen, "pairing")
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pro Controller"}]})
        self.press("confirm")
        self.assertEqual(c.screen, "install")
        self.assertEqual(c.install_view()["hint"], "")
        # Try from USB skips repeating the pairing screen when a pad was already paired.
        self.press("down", "confirm")
        self.assertEqual(c.screen, "setupwifi")

    def test_install_screen_shows_pairing_hint_when_skipped_without_pad(self):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": []})
        c.on_input({"event": "pads", "pads": []})
        self.bt.up = True
        c.on_bt_up()
        self.status()
        self.assertEqual(c.screen, "pairing")
        self.press("confirm")
        self.assertEqual(c.screen, "install")
        self.assertIn("pairing mode", c.install_view()["hint"])

    def test_setup_does_not_steal_pre_install_pairing(self):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": []})
        c.on_input({"event": "pads", "pads": []})
        self.bt.up = True
        c.on_bt_up()
        self.status()
        self.assertEqual((c.screen, c.pair_return), ("pairing", "install"))
        # First-time setup status arriving after pre-install pairing opens must not hijack it.
        self.sys(network(in_use=None), setup=True, tv="lg-1080p")
        self.assertEqual((c.screen, c.pair_return, c.setup), ("pairing", "install", None))

    def test_live_usb_suppresses_low_storage_toast(self):
        c = self.connect()
        self.status()
        c.on_sup({"reply_to": "storage", "ok": True, "free": 600 << 20, "total": 3 << 30})
        self.assertEqual(c.toasts_said, [])
        self.press("down", "confirm")
        c.on_sup({"event": "system_update", "update": {"eligible": False, "reason": "live_usb"}})
        c.on_sup({"reply_to": "storage", "ok": True, "free": 500 << 20, "total": 3 << 30})
        self.assertEqual(c.toasts_said, [])
