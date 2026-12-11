"""USB re-enumeration, sudo, and post-flush errors across host transports."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import flash_host as host, flash_host_windows as windows


class RecoveryTests(unittest.TestCase):
    def test_sudo_refreshes_expired_credentials_and_skips_prompt_when_cached(self):
        calls = [
            subprocess.CompletedProcess([], 1),  # first call: cache expired
            subprocess.CompletedProcess([], 0),  # sudo -v succeeds
            subprocess.CompletedProcess([], 0),  # second call: still cached
            subprocess.CompletedProcess([], 1),  # third call: expired after long write
            subprocess.CompletedProcess([], 0),  # sudo -v refreshes
        ]
        with (mock.patch.object(host.sys.stdin, "isatty", return_value=True),
              mock.patch.object(host.shutil, "which", return_value="/bin/sudo"),
              mock.patch.object(host.subprocess, "run", side_effect=calls) as run):
            for argv in (["rpiboot", "-V"], ["writer"], ["rkdeveloptool", "wl"]):
                self.assertEqual(host.sudo_argv(argv), ["/bin/sudo", "-n", "--", *argv])
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                ["/bin/sudo", "-n", "true"], ["/bin/sudo", "-v"],
                ["/bin/sudo", "-n", "true"],
                ["/bin/sudo", "-n", "true"], ["/bin/sudo", "-v"],
            ])

    def test_sudo_in_scripts_and_missing_sudo(self):
        with (mock.patch.object(host.sys.stdin, "isatty", return_value=False),
              mock.patch.object(host.shutil, "which", return_value="/bin/sudo") as lookup,
              mock.patch.object(host.subprocess, "run") as run):
            self.assertEqual(host.sudo_argv(["writer"]), ["/bin/sudo", "-n", "--", "writer"])
            run.assert_not_called()
            lookup.return_value = None
            with self.assertRaisesRegex(Fail, "Install sudo"):
                host.sudo_argv(["writer"])

    def test_linux_recognizes_native_sd_even_with_rm_zero_but_rejects_emmc(self):
        with tempfile.TemporaryDirectory() as tmp:
            node = Path(tmp) / "mmcblk0"
            (node / "device").mkdir(parents=True)
            row = {"type": "disk", "ro": False, "rm": False, "size": 65536, "log-sec": 512, "tran": None,
                   "maj:min": "179:0", "path": "/dev/mmcblk0", "name": "mmcblk0", "model": None,
                   "serial": None, "mountpoints": []}
            with mock.patch.object(Path, "resolve", return_value=node):
                for kind in ("MMC", "SD", "SDIO"):
                    (node / "device/type").write_text(kind)
                    actual = host._linux_disk(row)
                    self.assertEqual(actual is not None, kind == "SD")
                self.assertIsNone(host._linux_disk({**row, "mountpoints": ["/"]}))

    def test_linux_inventory_skips_disappearing_disks_and_propagates_permission_errors(self):
        data = json.dumps({"blockdevices": [{}, {}]}).encode()
        disk = host.Disk("/dev/sda", 2048, "USB", "diskseq")
        with (mock.patch.object(host, "command", return_value=data),
              mock.patch.object(host, "_linux_disk", side_effect=[FileNotFoundError(), disk]) as examine):
            self.assertEqual(host._linux_disks(), [disk])
            examine.side_effect = PermissionError()
            with self.assertRaises(PermissionError):
                host._linux_disks()

    def test_linux_recovery_handles_missing_usb_sysfs(self):
        with mock.patch.object(Path, "iterdir", side_effect=FileNotFoundError()):
            self.assertEqual(host._linux_recovery(), [])

    def test_incomplete_recovery_identification_retries_the_whole_snapshot(self):
        dev = host.Recovery("rk3588", "usb2", True)
        with (mock.patch.object(host, "_recovery_snapshot", side_effect=[host.DiscoveryPending("..."), [dev]]) as snap,
              mock.patch.object(host.time, "sleep")):
            self.assertEqual(host.recovery_devices(), [dev])
            snap.side_effect = host.DiscoveryPending("missing port")
            with self.assertRaisesRegex(Fail, "missing port"):
                host.recovery_devices()
            snap.side_effect = Fail("permissions")
            with self.assertRaisesRegex(Fail, "permissions"):
                host.recovery_devices()

    def test_windows_half_enumerated_disks_and_disabled_device(self):
        with mock.patch.object(windows, "_powershell", return_value=[{"number": 2, "size": None},
                {"number": 1, "size": 512, "sector": None}]):
            self.assertEqual(windows.disks(), [])
        row = {"id": "USB\\VID_2207&PID_350B\\A", "location": None, "service": None, "problem": 28}
        with mock.patch.object(windows, "_powershell", return_value=[row]) as inventory:
            with self.assertRaises(host.DiscoveryPending):
                windows.recovery()
            inventory.return_value = [{**row, "problem": 1, "location": "USB(1)"}]
            with self.assertRaises(host.DiscoveryPending):
                windows.recovery()
            inventory.return_value = [{**row, "problem": 14, "location": "USB(1)"}]
            with self.assertRaisesRegex(Fail, "restart"):
                windows.recovery()
            inventory.return_value = [{**row, "problem": 22, "location": "USB(1)"}]
            with self.assertRaisesRegex(Fail, "problem 22"):
                windows.recovery()

    def test_mac_empty_usb_tree_and_internal_removable_sd_readers(self):
        with mock.patch.object(host, "command", return_value=b""):
            self.assertEqual(host._mac_usb_tree(), ([], {}))
        fake_stat = mock.Mock(st_ino=99, st_birthtime=1234)
        infos = {
            "physical": {"WholeDisks": ["disk0", "disk2", "disk3"]},
            "disk2": {"WholeDisk": True, "Writable": True, "TotalSize": 65536, "DeviceBlockSize": 512,
                      "Internal": True, "BusProtocol": "USB", "RemovableMedia": True, "MediaName": "SD Reader"},
            "disk3": {"WholeDisk": True, "Writable": True, "TotalSize": 65536, "DeviceBlockSize": 512,
                      "Internal": True, "BusProtocol": "Apple Fabric", "RemovableMedia": False, "MediaName": "SSD"},
        }
        with (mock.patch.object(host, "_mac_system_disks", return_value={"disk0"}),
              mock.patch.object(host, "_mac_usb_tree", return_value=([], {})),
              mock.patch.object(host, "_mac_plist", side_effect=lambda *args: infos[args[-1]]),
              mock.patch.object(host.os, "stat", return_value=fake_stat)):
            found = host._mac_disks()
        self.assertEqual([d.path for d in found], ["/dev/disk2"])

    @unittest.skipUnless(os.name == "posix", "uses POSIX disk file descriptors")
    def test_linux_mmcblk_skips_absent_scsi_delete_without_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mmcblk0"
            path.touch()
            disk = host.Disk(str(path), 512, "SD", "179:0||1|")
            warning = io.StringIO()
            real_open = os.open
            with (mock.patch.object(sys, "platform", "linux"),
                  mock.patch.object(host, "_same_disk", return_value=disk),
                  mock.patch.object(host.stat, "S_ISBLK", return_value=True),
                  mock.patch.object(host.os, "open", side_effect=lambda p, f: real_open(p, f & ~os.O_EXCL)),
                  contextlib.redirect_stderr(warning)):
                with host._unix_target(disk) as output:
                    output.write(bytes(512))
            self.assertEqual(warning.getvalue(), "")

    def test_unidentified_mac_recovery_device_blocks_the_snapshot(self):
        tree = [{"idVendor": 0x2207, "idProduct": 0x350b, "locationID": 888},
                {"idVendor": 0x2207, "idProduct": 0x350b}]
        with mock.patch.object(host, "_mac_plist", return_value=tree), self.assertRaises(host.DiscoveryPending):
            host._mac_usb_tree()

    def test_gadget_poll_recovers_from_a_partial_usb_tree(self):
        disk = host.Disk("/dev/disk9", 8192, "Pi", "id", "port", True)
        with (mock.patch.object(host, "list_disks", side_effect=[
                [disk], host.DiscoveryPending("USB tree"), [disk], [disk]]) as disks,
              mock.patch.object(host.time, "monotonic", side_effect=range(100)),
              mock.patch.object(host.time, "sleep")):
            self.assertEqual(host.wait_pi_disk([], location="port"), disk)
            self.assertEqual(disks.call_count, 4)

    @unittest.skipUnless(os.name == "posix", "uses POSIX disk file descriptors")
    def test_flush_failures_abort_and_eject_failure_preserves_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "scratch"
            path.touch()
            disk = host.Disk(str(path), 512, "scratch", "id")
            warning = io.StringIO()
            with (mock.patch.object(sys, "platform", "darwin"),
                  mock.patch.object(host, "_same_disk", return_value=disk),
                  mock.patch.object(host.stat, "S_ISCHR", return_value=True),
                  mock.patch.object(host, "command", side_effect=[b"", Fail("eject busy")]) as diskutil,
                  contextlib.redirect_stderr(warning)):
                with host._unix_target(disk) as output:
                    output.write(bytes(512))
                self.assertIn("Eject the drive", warning.getvalue())
                self.assertIn("eject busy", warning.getvalue())
                diskutil.reset_mock(side_effect=True)
                with mock.patch.object(os, "fsync", side_effect=OSError("cache flush failed")), \
                        self.assertRaisesRegex(OSError, "cache flush failed"):
                    with host._unix_target(disk):
                        pass
                diskutil.assert_called_once_with("diskutil", "unmountDisk", disk.path)

    def test_windows_volume_lock_retries_conflicts_and_leaves_other_errors_alone(self):
        busy = OSError("busy")
        busy.winerror = 32
        with (mock.patch.object(windows, "_open_device", side_effect=[1, 2, 3, 4]) as open_device,
              mock.patch.object(windows, "_close") as close,
              mock.patch.object(windows.time, "sleep") as sleep,
              mock.patch.object(windows.time, "monotonic", side_effect=[0, .1, 2, 7, 10]),
              mock.patch.object(windows, "_control", side_effect=[busy, None, busy]) as control):
            self.assertEqual(windows._lock_volume("scratch"), 2)
            close.assert_called_once_with(1)
            sleep.assert_called_once_with(.25)
            with self.assertRaisesRegex(Fail, "Close File Explorer"):
                windows._lock_volume("scratch")
            lost = OSError("removed")
            lost.winerror = 1167
            control.side_effect = lost
            with self.assertRaisesRegex(OSError, "removed"):
                windows._lock_volume("scratch")
            self.assertEqual(open_device.call_count, 4)

    def test_fastboot_usb_discovery_across_hosts(self):
        self.assertEqual(host.BOOT_IDS[("18d1", "d00d")], "fastboot")
        self.assertEqual(windows.BOOT_IDS[("18d1", "d00d")], "fastboot")
        tree = [{"idVendor": 0x18d1, "idProduct": 0xd00d, "locationID": 0x14200000}]
        with mock.patch.object(host, "_mac_plist", return_value=tree):
            recovery, _ = host._mac_usb_tree()
        self.assertEqual(recovery, [host.Recovery("fastboot", str(0x14200000), True)])
        win_row = {"id": "USB\\VID_18D1&PID_D00D\\496CB7EC", "location": "PCIROOT(0)#USB(2)",
                   "service": "WINUSB", "problem": 0}
        with mock.patch.object(windows, "_powershell", return_value=[win_row]):
            self.assertEqual(windows.recovery(), [host.Recovery("fastboot", "PCIROOT(0)#USB(2)", True, False)])


if __name__ == "__main__":
    unittest.main()
