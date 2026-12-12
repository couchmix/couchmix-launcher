"""Controller actions for the live installer."""

from .library_ui import fmt_size


class InstallationScreens:
    def init_installation(self):
        self.installer = {}
        self.try_usb = False
        self.install_target = ""
        self.install_focus = 0
        self.install_submitted = False
        self.install_problem = ""
        self.install_paired = False

    def maybe_install_pairing(self):
        if (self.install_paired or self.try_usb or not self.installer.get("available")
                or self.installer.get("phase") != "ready" or self.install_submitted
                or self.confirm is not None or not self.pads_seen or self.connected()
                or not self.bt.up or self.pair_error or not self.state_known
                or self.state != "idle" or self.powering or self.screen not in ("install", "home")):
            return False
        self.install_paired = True
        return self.open_pairing("install")

    def install_busy(self):
        return self.install_submitted or self.installer.get("phase") == "installing"

    def update_installer(self, status):
        self.installer = status
        disks = status.get("disks") or []
        if self.confirm and self.confirm["cmd"] in ("install", "repair"):
            chosen = (self.confirm["id"], self.confirm["disk_id"])
            eligible = [(d["path"], d["id"]) for d in disks if self.confirm["cmd"] == "install" or d.get("repair")]
            if chosen not in eligible or status.get("phase") not in ("ready", "error"):
                self.confirm = None
        if self.install_target not in [d["path"] for d in disks]:
            self.install_target = disks[0]["path"] if disks else ""
        phase = status.get("phase")
        if phase in ("done", "error", "installing"):
            self.install_submitted = False
            self.install_problem = ""
        if phase == "installing":
            self.power_menu, self.power_ask = False, None
        self.check_sleep()
        if self.try_usb or (not status.get("available") and phase not in ("done", "installing", "error")):
            if self.screen == "pairing" and self.pair_return == "install":
                self.close_pairing("done")
            if self.screen == "install":
                self.confirm = None
                self.to_home()
                self.sync_pairing()
                self.check_setup()
            return
        if self.screen == "pairing" and self.pair_return == "install" and phase == "ready":
            return
        if self.screen != "install":
            self.close_screens()
            if not self.maybe_install_pairing():
                self.set_screen("install")
                self.sync_pairing()

    def install_error(self, message):
        self.install_submitted = False
        self.install_problem = self.safe_text(message, 640)

    def install_buttons(self):
        if self.install_submitted:
            return []
        if self.installer.get("phase") == "done":
            return [("poweroff", "Shut down")]
        if self.installer.get("phase") == "installing":
            return []
        disks = self.installer.get("disks") or []
        items = []
        if len(disks) > 1:
            items.append(("target", "Choose drive"))
        if any(d["path"] == self.install_target and d.get("repair") for d in disks):
            items.append(("repair", "Repair Couchmix (keeps games, saves & settings)"))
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
            message = message or "Press A to shut down, then unplug the USB drive and turn your console back on."
        elif phase == "ready":
            notice = next(iter(self.sys.get("device", {}).get("warnings") or []), None)
            message = (f"{notice} Try from USB first. See Settings → About for details." if notice else
                       "Choose a drive or try Couchmix from this USB." if len(self.installer.get("disks", [])) > 1 else
                       "Install Couchmix on this drive or try it from USB." if disk else "No available internal drive found.")
        message = self.install_problem or message
        buttons = self.install_buttons()
        self.install_focus = min(self.install_focus, max(0, len(buttons) - 1))
        hint = ""
        if phase == "ready" and not self.connected():
            pairing = next((p for p in self.pair_pads.values() if p.get("state") in ("pairing", "connecting")), None)
            if pairing:
                verb = "Pairing" if pairing["state"] == "pairing" else "Connecting"
                hint = f"{verb} {pairing['name']}…"
            elif self.bt.up and not self.pair_error:
                hint = "Put a controller in pairing mode, plug one in, or use a keyboard."
            else:
                hint = "Plug in a USB controller or use a keyboard."
        return {"title": "Couchmix is installed" if phase == "done" else "Install Couchmix",
                "line": message or "Preparing the installer…", "drive": self.disk_label(disk),
                "hint": hint,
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
                if self.setup["step"] == "pairing" and self.install_paired and self.connected():
                    self.setup_go("tv")
                else:
                    self.setup_show()
            else:
                self.check_setup()
        elif action == "confirm" and choice in ("install", "repair"):
            disk = next((d for d in self.installer["disks"] if d["path"] == self.install_target), None)
            if disk and disk.get("id"):
                self.confirm = {"cmd": choice, "id": disk["path"], "disk_id": disk.get("id"),
                                "name": self.disk_label(disk)}
        elif action == "confirm" and choice in ("poweroff", "restart"):
            power = "poweroff" if choice == "poweroff" else "reboot"
            if self.send_system("power", action=power):
                self.start_powering(power)

    @staticmethod
    def install_dialog(confirmation):
        disk = confirmation["name"]
        if confirmation["cmd"] == "repair":
            return {"kind": "confirm", "title": f"Repair {disk}?",
                    "body": "Both OS slots will be reset. Your games, saves and settings are preserved.",
                    "yes": "Repair Couchmix", "no": "Cancel"}
        return {"kind": "confirm", "title": f"Erase {disk}?",
                "body": f"All files and operating systems on {confirmation['id']} will be erased.",
                "yes": "Erase and install", "no": "Cancel"}

    def start_install(self, confirmation):
        self.confirm = None
        self.install_problem = ""
        args = {"target": confirmation["id"], "id": confirmation["disk_id"], "confirm": True}
        if confirmation["cmd"] == "repair":
            args["repair"] = True
        def proceed(**grant):
            self.install_submitted = self.system.send(cmd="install_start", **args, **grant)
            self.check_sleep()
            if not self.install_submitted:
                self.install_error("Lost contact with the system service. Try again.")

        self.authorize("install_start", confirmation["cmd"] + ":" + args["id"], "Install system software", proceed)
