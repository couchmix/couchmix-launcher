"""Controller actions for the live installer and Steam setup."""

from .library_ui import fmt_size


class InstallationScreens:
    def init_installation(self):
        self.installer = {}
        self.try_usb = False
        self.install_target = ""
        self.install_focus = 0
        self.install_submitted = False

    def update_installer(self, status):
        self.installer = status
        disks = status.get("disks") or []
        if self.confirm and self.confirm["cmd"] == "install":
            chosen = (self.confirm["id"], self.confirm["disk_id"])
            if chosen not in [(d["path"], d["id"]) for d in disks] or status.get("phase") not in ("ready", "error"):
                self.confirm = None
        if self.install_target not in [d["path"] for d in disks]:
            self.install_target = disks[0]["path"] if disks else ""
        phase = status.get("phase")
        if phase in ("done", "error", "installing"):
            self.install_submitted = False
        if self.try_usb or (not status.get("available") and phase not in ("done", "installing", "error")):
            if self.screen == "install":
                self.confirm = None
                self.to_home()
                self.sync_pairing()
                self.check_setup()
            return
        if self.screen != "install":
            self.close_screens()
            self.set_screen("install")
            self.sync_pairing()

    def install_error(self, message):
        self.install_submitted = False
        self.installer.update(phase="error", message=message)

    def install_buttons(self):
        if self.install_submitted:
            return []
        if self.installer.get("phase") == "done":
            return [("restart", "Restart")]
        if self.installer.get("phase") == "installing":
            return []
        disks = self.installer.get("disks") or []
        items = []
        if len(disks) > 1:
            items.append(("target", "Choose drive"))
        if disks:
            items.append(("install", "Install Couchmix to this PC"))
        return items + [("try", "Try from USB")]

    def install_view(self):
        if self.screen != "install":
            return {}
        disk = next((d for d in self.installer.get("disks", []) if d["path"] == self.install_target), {})
        phase = self.installer.get("phase")
        message = self.installer.get("message")
        if phase == "done":
            message = message or "Unplug the USB drive and press A to restart."
        elif phase == "ready":
            message = "Try from USB keeps your changes on the USB drive. Installing starts with a fresh console."
        buttons = self.install_buttons()
        self.install_focus = min(self.install_focus, max(0, len(buttons) - 1))
        return {"title": "Couchmix is installed" if phase == "done" else "Install Couchmix",
                "line": message or "Preparing the installer…", "drive": self.disk_label(disk),
                "progress": self.installer.get("progress", 0) if phase == "installing" else -1,
                "buttons": [label for _, label in buttons], "focus": self.install_focus}

    @staticmethod
    def disk_label(disk):
        if not disk:
            return ""
        return " · ".join(filter(None, [disk.get("model"), fmt_size(disk.get("size")), disk.get("path")]))

    def press_install(self, action):
        buttons = self.install_buttons()
        if not buttons:
            return
        self.install_focus = min(self.install_focus, len(buttons) - 1)
        choice = buttons[self.install_focus][0]
        if choice == "target" and action in ("left", "right", "confirm"):
            disks = self.installer["disks"]
            paths = [d["path"] for d in disks]
            offset = -1 if action == "left" else 1
            self.install_target = paths[(paths.index(self.install_target) + offset) % len(paths)]
        elif action in ("up", "down"):
            self.install_focus = max(0, min(len(buttons) - 1, self.install_focus + (1 if action == "down" else -1)))
        elif action == "confirm" and choice == "try":
            self.try_usb = True
            self.to_home()
            self.sync_pairing()
            if self.setup:
                self.setup_show()
            else:
                self.check_setup()
        elif action == "confirm" and choice == "install":
            disk = next((d for d in self.installer["disks"] if d["path"] == self.install_target), None)
            if disk and disk.get("id"):
                self.confirm = {"cmd": "install", "id": disk["path"], "disk_id": disk.get("id"),
                                "name": self.disk_label(disk)}
        elif action == "confirm" and choice == "restart":
            if self.send_system("power", action="reboot"):
                self.start_powering("reboot")

    def start_install(self, confirmation):
        args = {"target": confirmation["id"], "id": confirmation["disk_id"], "confirm": True}
        self.install_submitted = self.system.send(cmd="install_start", **args)
        if not self.install_submitted:
            self.install_error("Lost contact with the system service. Try again.")

    def account_name(self):
        if self.steam_account.get("signed_in") is False:
            return None
        return self.steam_account.get("persona_name") or self.steam_account.get("account_name")

    def setupsteam_view(self):
        if self.screen != "setupsteam":
            return {}
        account = self.account_name()
        return {"title": "Steam", "line": f"Signed in as {account}" if account else
                "Open Steam to download the Valve client and sign in with a QR code. Press Home to return.",
                "buttons": ["Open Steam", "Continue" if account else "Skip"], "focus": self.setup_sel}

    def press_setupsteam(self, action):
        if action in ("left", "right", "up", "down"):
            self.setup_sel = int(action in ("right", "down"))
        elif action == "back":
            self.setup_back()
        elif action == "confirm" and self.setup_sel == 0:
            self.choose(("game", "steam:client"))
        elif action == "confirm":
            self.setup_go("profile")
