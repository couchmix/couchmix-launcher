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
    def test_return_from_steam_offers_continue(self):
        c = self.connect()
        c.start_setup()
        c.setup_go("steam")
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "steam:client"})
        for state in ("launching", "running", "paused"):
            c.on_sup({"event": "state", "state": state, "game": "steam:client", "steam_session": True})
        c.on_sup({"reply_to": "library", "ok": True, "games": [],
                  "steam_account": {"persona_name": "Nova", "account_name": "player"}})
        view = c.setupsteam_view()
        self.assertEqual((view["line"], view["focus"], view["buttons"][1]), ("Signed in as Nova", 1, "Continue"))
        self.press("confirm")
        self.assertEqual(c.screen, "profile")

    def test_signed_out_profile_does_not_display_last_persona_as_signed_in(self):
        c = self.connect()
        c.on_sup({"reply_to": "library", "ok": True, "games": [],
                  "steam_account": {"signed_in": False, "persona_name": "Previous player"}})
        self.assertIsNone(c.account_name())

    def test_offline_bootstrap_dialog_opens_network_settings(self):
        c = self.connect()
        c.choose(("game", "steam:client"))
        c.on_sup({"reply_to": "launch", "ok": False, "reason": "steam_offline"})
        self.assertIn("internet", c.dialog_view()["title"])
        self.press("confirm")
        self.assertEqual((c.screen, c.section()), ("settings", "network"))
