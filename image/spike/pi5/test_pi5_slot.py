import importlib.util
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch


SPEC = importlib.util.spec_from_file_location("pi5_slot", Path(__file__).with_name("slot.py"))
pi5 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pi5)


class Pi5SlotTests(unittest.TestCase):
    def setUp(self):
        platform = Path(__file__).resolve().parents[3] / "system/couchmix_system"
        self.enterContext(patch.object(sys, "path", [str(platform), *sys.path]))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.card = self.work / "card"
        self.card.mkdir()
        subprocess.run([sys.executable, "-I", pi5.__file__, "init-card", self.card], check=True)
        self.patch("CARD", self.card)
        self.dt = self.work / "bootloader"
        self.dt.mkdir()
        self.patch("BOOTLOADER", self.dt)
        self.blocks = self.work / "block"
        self.blocks.mkdir()
        self.disk = self.work / "disk"
        self.disk.mkdir()
        self.patch("BLOCK", self.blocks)
        self.cmdline = self.work / "cmdline"
        self.patch("CMDLINE", self.cmdline)
        for slot in ("A", "B"):
            part = self.disk / f"ROOT_{slot}"
            part.mkdir()
            (part / "partition").write_text("4" if slot == "A" else "5")
            (part / "uevent").write_text(f"PARTNAME=ROOT_{slot}\n")
            (self.blocks / part.name).symlink_to(part)
        self.mount = self.patch("mounted_partition", side_effect=lambda point, label, number: self.disk / label)

    def patch(self, attribute, *args, **kwargs):
        scope = patch.object(pi5, attribute, *args, **kwargs)
        self.addCleanup(scope.stop)
        return scope.start()

    def simulate_boot(self, partition, tryboot):
        self.cmdline.write_text("root=PARTLABEL=ROOT_" + ("A" if partition == 2 else "B"))
        for field, value in (("partition", partition), ("tryboot", tryboot)):
            (self.dt / field).write_bytes(struct.pack(">I", value))

    def test_trial_fallback_and_confirmation_in_both_directions(self):
        self.simulate_boot(2, 0)
        with patch.object(subprocess, "run") as reboot:
            pi5.run("trial")
            reboot.assert_called_once_with(["/usr/bin/systemctl", "--no-block", "--reboot-argument=0 tryboot", "reboot"], check=True)
        self.assertEqual(pi5.read_default(self.card), "A")
        self.simulate_boot(3, 1)
        self.assertTrue(pi5.boot_status()["trial"])
        self.mount.assert_has_calls([call(self.card, "COUCHMIX", 1),
                                     call(pi5.FIRMWARE, "BOOT_B", 3),
                                     call(Path("/"), "ROOT_B", 5)])
        with self.assertRaisesRegex(ValueError, "already running"):
            pi5.run("trial")
        # After an unconfirmed B boot, the selector still defaults to A.
        self.simulate_boot(2, 0)
        self.assertFalse(pi5.boot_status()["trial"])
        for partition, default in ((3, "B"), (2, "A")):
            self.simulate_boot(partition, 1)
            pi5.run("confirm")
            state = pi5.boot_status()
            self.assertEqual(state["default"], default)
            self.assertFalse(state["trial"])

    def test_reboot_job_distinguishes_shutdown_signal_and_refusal(self):
        self.simulate_boot(2, 0)
        with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(-15, "systemctl")):
            pi5.run("trial")
        with (patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "systemctl")),
              self.assertRaises(subprocess.CalledProcessError)):
            pi5.run("trial")
        self.assertEqual(pi5.read_default(self.card), "A")

    def test_refuses_unexpected_boot_mount_or_selector(self):
        self.simulate_boot(2, 0)
        with self.assertRaisesRegex(ValueError, "only a running"):
            pi5.run("confirm")
        self.simulate_boot(3, 0)
        with self.assertRaisesRegex(ValueError, "without tryboot"):
            pi5.run("confirm")
        self.simulate_boot(3, 1)
        earlier = self.mount.side_effect
        self.mount.side_effect = [Path("/disk1/card"), Path("/disk1/boot"), Path("/disk2/root")]
        with self.assertRaisesRegex(ValueError, "one disk"):
            pi5.run("confirm")
        self.mount.side_effect = earlier
        self.assertEqual(pi5.read_default(self.card), "A")
        (self.card / "autoboot.txt").write_text("[all]\nboot_partition=4\n")
        with self.assertRaisesRegex(ValueError, "damaged"):
            pi5.run("confirm")

    def test_kernel_and_firmware_provenance_checked_before_any_selector_write(self):
        alias = self.work / "disk-alias"
        alias.symlink_to(self.disk, target_is_directory=True)
        self.disk = alias
        self.simulate_boot(2, 0)
        self.assertEqual(pi5.boot_status()["running"], "A")
        self.simulate_boot(3, 1)
        for args in ("root=PARTLABEL=ROOT_A", "root=PARTLABEL=ROOT_B root=PARTLABEL=ROOT_B"):
            self.cmdline.write_text(args)
            with self.assertRaisesRegex(ValueError, "kernel root"):
                pi5.run("confirm")
        self.simulate_boot(3, 1)
        decoy = self.work / "other-disk/partition5"
        decoy.mkdir(parents=True)
        (decoy / "partition").write_text("5")
        (decoy / "uevent").write_text("PARTNAME=ROOT_B\n")
        (self.blocks / "other").symlink_to(decoy)
        with self.assertRaisesRegex(ValueError, "uniquely"):
            pi5.run("confirm")
        self.assertEqual(pi5.read_default(self.card), "A")

    def test_failed_file_flush_preserves_previous_selector(self):
        with patch.object(os, "fsync", side_effect=OSError("injected I/O error")):
            with self.assertRaises(OSError):
                pi5.durable_selector(self.card, "B")
        self.assertEqual(pi5.read_default(self.card), "A")
        self.assertEqual(list(self.card.iterdir()), [self.card / "autoboot.txt"])

    def test_configure_boot_on_copy_keeps_kernel_options(self):
        boot = self.work / "boot"
        boot.mkdir()
        cmdline = boot / "cmdline.txt"
        cmdline.write_text("console=serial0,115200 root=PARTUUID=1234-02 resize rootwait "
                           "init=/usr/lib/raspberrypi-sys-mods/firstboot panic=0\n")
        config = boot / "config.txt"
        config.write_text("[pi5]\ndtoverlay=nospi10\n")
        marker = boot / "couchmix-boot.txt"
        marker.touch()
        for slot in ("A", "B"):
            pi5.configure_boot(boot, slot)
            self.assertEqual(cmdline.read_text().split(),
                             ["console=serial0,115200", f"root=PARTLABEL=ROOT_{slot}", "rootwait", "panic=10", "oops=panic", "systemd.crash_action=reboot"])
        self.assertFalse(marker.exists())
        self.assertEqual(config.read_text(), "[pi5]\ndtoverlay=nospi10\n\n" + pi5.KERNEL_WATCHDOG)


if __name__ == "__main__":
    unittest.main()
