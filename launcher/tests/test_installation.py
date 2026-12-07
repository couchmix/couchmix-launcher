"""Controller actions at the live installer and optional Steam setup step."""

from test_console_network import NetBase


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
            c.on_system({"event": "system", "hardware": {"status": status, "warnings": [warning]},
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
        self.assertIn("Unplug", c.install_view()["line"])
        self.press("confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})

    def test_disk_unavailable_dismisses_installer(self):
        c = self.connect()
        self.status()
        self.press("confirm")
        self.status([])
        self.assertNotEqual(c.screen, "install")
        self.assertIsNone(c.confirm)
        self.assertIsNone(self.system.last("install_start"))


class SteamSetup(NetBase):
    def test_consent_starts_background_bootstrap_then_link_returns_to_setup(self):
        c = self.connect()
        self.sys()
        c.start_setup()
        c.setup_go("steam")
        self.assertIn("Steam Subscriber Agreement", c.setupsteam_view()["line"])
        self.assertNotIn("steam_bootstrap", self.sup.cmds())
        self.press("confirm")
        self.assertEqual(self.sup.last("steam_bootstrap"), {"cmd": "steam_bootstrap", "consent": True})
        c.on_sup({"event": "steam_status", "steam_consent": True, "steam_bootstrap": "downloading"})
        self.assertEqual(c.setupsteam_view()["buttons"], ["Continue setup"])
        c.on_sup({"event": "steam_status", "steam_bootstrap": "ready"})
        self.assertEqual(c.setupsteam_view()["buttons"], ["Sign in to Steam", "Skip"])
        self.press("confirm")
        self.assertEqual(self.sup.last("steam_link"), {"cmd": "steam_link"})
        c.on_sup({"event": "steam_status", "steam_handoff": "link"})
        self.press("home")
        self.assertEqual(self.sup.last("steam_link_cancel"), {"cmd": "steam_link_cancel"})
        c.on_sup({"event": "steam_linked", "steam_handoff": None,
                  "steam_account": {"signed_in": True, "persona_name": "Nova", "account_name": "test"}})
        self.assertEqual(c.setupsteam_view()["line"], "Signed in as Nova · 0 games ready")
        self.press("confirm")
        self.assertEqual(c.screen, "profile")

    def test_setup_can_finish_while_steam_downloads(self):
        c = self.connect()
        c.start_setup()
        c.setup_go("steam")
        c.on_sup({"event": "steam_status", "steam_consent": True, "steam_bootstrap": "downloading"})
        self.press("confirm")
        self.assertEqual(c.screen, "profile")
        self.assertNotIn("steam_link", self.sup.cmds())
        c.on_sup({"event": "steam_status", "steam_bootstrap": "ready"})
        self.assertEqual(c.screen, "profile")

    def test_signed_out_profile_does_not_display_last_persona_as_signed_in(self):
        c = self.connect()
        c.on_sup({"reply_to": "library", "ok": True, "games": [],
                  "steam_account": {"signed_in": False, "persona_name": "Previous player"}})
        self.assertIsNone(c.account_name())

    def test_offline_bootstrap_dialog_opens_network_settings(self):
        c = self.connect()
        c.on_sup({"reply_to": "steam_bootstrap", "ok": False, "reason": "steam_offline"})
        self.assertIn("internet", c.dialog_view()["title"])
        self.press("confirm")
        self.assertEqual((c.screen, c.section()), ("settings", "network"))
