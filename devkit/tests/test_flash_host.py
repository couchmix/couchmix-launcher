"""Target selection, recovery correlation, and the privilege boundary. No disk writes."""
import dataclasses
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
from cli_common import Fail
from kit import flash_host as host
from kit import flash
from kit import flash_host_windows as windows


class HostTests(unittest.TestCase):
    drive = host.Disk("/dev/sdb", 65536, "Pi storage", "attachment", "1-2", True)

    def test_shared_maskrom_id_requires_explicit_board_before_using_loader(self):
        family = host.BOOT_IDS[("2207", "350b")]
        self.assertEqual(family, "rk3588")
        target = host.Recovery(family, "1-2", True)
        with mock.patch.object(flash, "poll_recovery", return_value=[target]), mock.patch.object(flash, "say"):
            for yes in (True, False):
                args = mock.Mock(board=None, device=None, yes=yes)
                with self.assertRaisesRegex(Fail, "--board rock5c or --board opi5b"):
                    flash.choose_target(args)
                for args.board in ("rock5c", "opi5b"):
                    self.assertEqual(flash.choose_target(args), (target, None))

    def test_requires_new_gadget_on_same_port(self):
        previous = dataclasses.replace(self.drive, path="/dev/sda")
        unrelated = dataclasses.replace(self.drive, path="/dev/sdc", gadget=False)
        other_pi = dataclasses.replace(self.drive, path="/dev/sdd", location="2-4")
        with mock.patch.object(host, "list_disks", return_value=[self.drive, previous, unrelated, other_pi]), \
                mock.patch.object(host.time, "monotonic", side_effect=range(0, 20)), \
                mock.patch.object(host.time, "sleep"):
            self.assertEqual(host.wait_pi_disk([previous], location="1-2"), self.drive)
        for disks in ([unrelated, other_pi, previous], [self.drive, dataclasses.replace(self.drive, path="/dev/sde")]):
            with mock.patch.object(host, "list_disks", return_value=disks), \
                    mock.patch.object(host.time, "sleep"), \
                    mock.patch.object(host.time, "monotonic", side_effect=range(0, 10)), self.assertRaises(Fail):
                host.wait_pi_disk([previous], timeout=3, location="1-2")

    def test_explicit_target_must_match_current_whole_disk(self):
        for path in ("/dev/sda", "/dev/sdb1", "/dev/sdb/../sdb"):
            with mock.patch.object(host, "list_disks", return_value=[self.drive]), self.assertRaises(Fail):
                host.get_disk(path)
        with mock.patch.object(host, "list_disks", return_value=[dataclasses.replace(self.drive, sector=4096)]), \
                self.assertRaisesRegex(Fail, "512-byte"):
            host.get_disk("/dev/sdb")

    def test_refuses_changed_attachment_capacity_and_unaligned_image(self):
        with mock.patch.object(host, "get_disk", return_value=self.drive), mock.patch.object(host, "_unix_target") as t:
            for identity, size in [("different", 512), ("attachment", 65536 + 512), ("attachment", 1)]:
                with self.assertRaises(Fail):
                    host._worker(self.drive.path, identity, size, io.BytesIO(b"x"))
            t.assert_not_called()

    def test_checks_length_and_handles_partial_writes(self):
        class ShortWrite(io.BytesIO):
            def write(self, data):
                return super().write(data[:13])
        sink = ShortWrite()
        host._transfer(io.BytesIO(b"x" * 1024), sink, 1024)
        self.assertEqual(sink.getvalue(), b"x" * 1024)
        for size in (511, 513):
            with self.assertRaises(Fail):
                host._transfer(io.BytesIO(b"x" * size), io.BytesIO(), 512)
            with self.assertRaises(Fail):
                host._send_chunks([b"x" * size], io.BytesIO(), 512)

    def test_helper_imports_from_source_and_zipapp_with_isolated_python(self):
        # Invalid paths only: exercise the real elevated interpreter bootstrap
        # as an ordinary user without allowing the worker to reach a device.
        if not sys.platform.startswith("linux"):
            self.skipTest("uses native Linux disk inventory")
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "couch mix.pyz"
            subprocess.run([sys.executable, DEV / "build-zipapp.py", "-o", archive], check=True)
            for location in (Path(host.__file__), archive / "kit" / "flash_host.py"):
                with mock.patch.object(host, "__file__", str(location)):
                    argv = host._helper_argv(dataclasses.replace(self.drive, path="/not-a-device"), 512)
                result = subprocess.run(argv, input=b"", capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"isn't an available", result.stderr)

    def test_linux_refuses_system_mount_stacks_and_internal_media(self):
        base = {"type": "disk", "tran": "usb", "ro": False, "rm": False, "size": 2**30, "mountpoints": []}
        for attrs in ({"tran": "nvme"}, {"ro": True}, {"mountpoints": ["/"]},
                      {"children": [{"type": "part", "mountpoints": ["/boot/efi"]}]},
                      {"children": [{"type": "part", "mountpoints": [], "children": [{"type": "crypt"}]}]},
                      {"children": [{"type": "part", "mountpoints": ["[SWAP]"]}]}):
            self.assertIsNone(host._linux_disk({**base, **attrs}))

    def test_linux_classifies_disk_by_physical_usb_ancestor(self):
        with tempfile.TemporaryDirectory() as tmp:
            usb = Path(tmp) / "1-2"
            disk = usb / "block" / "sda"
            disk.mkdir(parents=True)
            (usb / "idVendor").write_text("0a5c\n")
            (usb / "idProduct").write_text("0104\n")
            (disk / "diskseq").write_text("42\n")
            row = {"type": "disk", "tran": "usb", "ro": False, "rm": False, "size": 65536, "log-sec": 512,
                   "mountpoints": [], "maj:min": "8:0", "path": "/dev/sda", "serial": "xyz", "model": " SD ",
                   "children": [{"type": "part", "mountpoints": ["/media/kit/BOOT"]}]}
            with mock.patch.object(Path, "resolve", return_value=disk):
                found = host._linux_disk(row)
            self.assertTrue(found.gadget)
            self.assertEqual((found.location, found.mounts, found.model), ("1-2", ("/media/kit/BOOT",), "SD"))
            self.assertIn("|42|", found.identity)

    def test_mac_protects_all_physical_stores_of_root_container(self):
        def diskutil(*args):
            return {"/": {"ParentWholeDisk": "disk5", "APFSContainerReference": "disk5"},
                    "-plist": {"Containers": [{"ContainerReference": "disk5", "PhysicalStores": [
                        {"DeviceIdentifier": "disk9s2"}, {"DeviceIdentifier": "disk0s2"}]}]},
                    "disk0s2": {"ParentWholeDisk": "disk0"}, "disk9s2": {"ParentWholeDisk": "disk9"}}[args[-1]]
        with mock.patch.object(host, "_mac_plist", side_effect=diskutil):
            self.assertEqual(host._mac_system_disks(), {"disk0", "disk9"})

    def test_mac_tracks_usb_gadget_descendants(self):
        tree = [{"idVendor": 0x0a5c, "idProduct": 0x0104, "locationID": 888, "IORegistryEntryChildren": [
                {"IORegistryEntryChildren": [{"Whole": True, "BSD Name": "disk4", "IORegistryEntryID": 45}]}]},
                {"idVendor": 0x2207, "idProduct": 0x350b, "locationID": 777}]
        with mock.patch.object(host, "_mac_plist", return_value=tree):
            recovery, disks = host._mac_usb_tree()
        self.assertEqual(recovery, [host.Recovery("rk3588", "777", True)])
        self.assertEqual(disks["disk4"], ("888", host.GADGET, 45))

    @unittest.skipUnless(sys.platform == "win32", "requires Windows raw handle APIs")
    def test_windows_aligned_write_to_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp) / "fake disk.bin"
            scratch.touch()
            disk = dataclasses.replace(self.drive, path=str(scratch))
            with mock.patch.object(windows, "_same_disk", return_value=disk), \
                    mock.patch.object(windows, "_control") as ioctl, windows.target(disk) as drive:
                host._transfer(io.BytesIO(b"x" * 65536), drive, 65536)
                drive.seek(32768)
                self.assertEqual(drive.read(512), b"x" * 512)
                drive.seek(32768)
                self.assertEqual(drive.write(b"R" * 512), 512)
                drive.flush()
            self.assertEqual(scratch.read_bytes(), b"x" * 32768 + b"R" * 512 + b"x" * 32256)
            self.assertEqual(ioctl.call_args.args[1], 0x002d4808)

    @unittest.skipUnless(sys.platform == "win32", "requires Windows process handles")
    def test_windows_anonymous_pipe_transports_image_and_reports_failure(self):
        # CI's elevated account exercises runas without a UAC prompt. Never
        # request administrator access just to run this test on a developer PC.
        import ctypes
        if not ctypes.windll.shell32.IsUserAnAdmin():
            self.skipTest("requires already elevated Windows runner")
        script = ("import sys; sys.path.insert(0,sys.argv.pop(1)); "
                  "from kit.flash_host_windows import worker_pipe; "
                  "expected=int(sys.argv.pop(1)); "
                  "\nwith worker_pipe(*map(int,sys.argv[1:])) as src:\n"
                  " if len(src.read()) != expected: raise ValueError('length mismatch')")
        argv = [sys.executable, "-I", "-B", "-c", script, str(DEV)]
        with windows.elevated_pipe([*argv, "65536"]) as sink:
            host._send_chunks([b"x" * 65536], sink, 65536)
        with self.assertRaisesRegex(Fail, "length mismatch"):
            with windows.elevated_pipe([*argv, "512"]) as sink:
                sink.write(b"short")

    def test_windows_unbound_driver_and_gadget_ancestry(self):
        row = {"id": "USB\\VID_2207&PID_350B\\A", "location": "USBROOT(0)#USB(1)", "problem": 28, "service": None}
        with mock.patch.object(windows, "_powershell", return_value=[row]):
            self.assertEqual(windows.recovery(), [host.Recovery("rk3588", row["location"], False, True)])
        with mock.patch.object(windows, "_powershell", return_value=[{**row, "problem": 0, "service": "WinUSB"}]):
            self.assertEqual(windows.recovery(), [host.Recovery("rk3588", row["location"], True)])
        with mock.patch.object(windows, "_powershell", return_value=[{**row, "problem": 0, "service": "rockusb"}]), \
                self.assertRaisesRegex(Fail, "rockusb"):
            windows.recovery()
        row = {"number": 2, "size": 65536, "model": "Pi", "sector": 512, "instance": "USBSTOR\\test",
               "serial": "001", "arrival": "123", "usb": "USB\\VID_0A5C&PID_0104\\board", "location": "port",
               "volumes": ["vol1"]}
        with mock.patch.object(windows, "_powershell", return_value=[row]):
            item, = windows.disks()
        self.assertEqual(item.path, r"\\.\PhysicalDrive2")
        self.assertTrue(item.gadget)
        self.assertEqual(item.location, "port")
        self.assertEqual(item.mounts, ("vol1",))


if __name__ == "__main__":
    unittest.main()
