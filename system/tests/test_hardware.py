"""An installed console's PCI, DRM and boot facts, without requiring a GPU."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from couchmix_system import hardware, hw_check
from couchmix_system.sound import Sink


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value)


class ConsoleFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sys = self.root / "sys"
        self.proc = self.root / "proc"
        self.dev = self.root / "dev"
        self.usr = self.root / "usr"
        put(self.proc / "meminfo", "MemTotal:       12582912 kB\n")
        put(self.proc / "cpuinfo", "vendor_id : GenuineIntel\nmodel name : Test CPU\nmicrocode : 0x27\n")
        put(self.sys / "class/dmi/id/product_name", "Test PC")
        self.efi = self.sys / "firmware/efi"
        put(self.efi / "fw_platform_size", "64\n")
        var = self.efi / "efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
        var.parent.mkdir()
        var.write_bytes(b"\x07\0\0\0\x01")
        self.roots = dict(sys_root=self.sys, proc_root=self.proc, dev_root=self.dev)
        patch = mock.patch.object(hardware.platform, "machine", return_value="x86_64")
        patch.start()
        self.addCleanup(patch.stop)

    def gpu(self, n, vendor="0x8086", driver="i915", *, connected=True, render=True):
        pci = self.sys / f"bus/pci/devices/0000:00:0{n}.0"
        for name, value in (("class", "0x030000"), ("device", f"0x012{n}"), ("vendor", vendor)):
            put(pci / name, value)
        if driver:
            (pci / "driver").symlink_to(f"../../../drivers/{driver}")
        drm = self.sys / "class/drm"
        card = drm / f"card{n}"
        card.mkdir(parents=True)
        (card / "device").symlink_to(pci)
        put(drm / f"card{n}-HDMI-A-1/status", "connected" if connected else "disconnected")
        if render:
            node = drm / f"renderD{128+n}"
            node.mkdir()
            (node / "device").symlink_to(pci)
            put(self.dev / "dri" / node.name, "")
        return pci

    def report(self, probe=None):
        return hardware.classify(probe, **self.roots)

    @staticmethod
    def reasons(result):
        return [w["code"] for w in result["warnings"]]


class Classification(ConsoleFixture):
    def test_intel_and_amd_versions_and_secure_boot(self):
        pci = self.gpu(0)
        probe = {"graphics": {"vulkan": "1.3"}, "details": {"vulkan": "Intel UHD"}}
        hw = self.report(probe)
        self.assertEqual((hw["status"], hw["gpu"], hw["memory_total_mb"]), ("supported", "Intel UHD (i915 / Vulkan 1.3)", 12288))
        self.assertTrue(hw["secure_boot"])
        self.assertEqual(hw["cpu"]["microcode"], "0x27")
        self.assertEqual(hw["gpus"][0]["connected"], ["card0-HDMI-A-1"])
        put(pci / "vendor", "0x1002")
        (pci / "driver").unlink()
        (pci / "driver").symlink_to("../../../drivers/amdgpu")
        self.assertEqual(self.report({"graphics": {"vulkan": "1.10"}})["status"], "supported")

    def test_hybrid_vulkan_is_attributed_to_the_connected_card(self):
        self.gpu(0)
        self.gpu(1, "0x10de", "nouveau", connected=False)
        probe = {"graphics": {"vulkan": "1.4"}, "details": {"vulkan": "NVIDIA"},
                 "vulkan_devices": [{"vendor": "0x10de", "device": "0x0121", "version": "1.4", "name": "NVIDIA"},
                                    {"vendor": "0x8086", "device": "0x0120", "version": "1.2", "name": "Intel UHD"}]}
        hw = self.report(probe)
        self.assertEqual(hw["gpu"], "Intel UHD (i915 / Vulkan 1.2)")
        self.assertEqual(self.reasons(hw), ["vulkan_too_old", "hybrid_nvidia_ignored"])
        probe["vulkan_devices"][1]["version"] = "1.3"
        self.assertEqual(self.report(probe)["status"], "supported")
        put(self.sys / "class/drm/card1-HDMI-A-1/status", "connected")
        self.assertEqual(self.reasons(self.report(probe))[0], "nvidia_unsupported")
        for n in (0, 1):
            put(self.sys / f"class/drm/card{n}-HDMI-A-1/status", "disconnected")
        self.assertIn("hybrid_output_unknown", self.reasons(self.report(probe)))

    def test_unbound_nvidia_and_legacy_amd(self):
        pci = self.gpu(0, "0x10de", None, render=False)
        self.assertEqual(self.reasons(self.report()), ["nvidia_unsupported"])
        put(pci / "vendor", "0x1002")
        (pci / "driver").symlink_to("../../../drivers/radeon")
        self.assertEqual(self.reasons(self.report()), ["legacy_amd_radeon"])
        self.assertEqual(self.reasons(self.report({"graphics": {"vulkan": "1.2"}})), ["legacy_amd_radeon"])

    def platform_gpu(self, n, connected):
        platform = self.sys / "devices/platform/simple-framebuffer.0"
        platform.mkdir(parents=True)
        (platform / "driver").symlink_to("../../../bus/platform/drivers/simple-framebuffer")
        drm = self.sys / "class/drm"
        (drm / f"card{n}").mkdir()
        (drm / f"card{n}/device").symlink_to(platform)
        put(drm / f"card{n}-Unknown-1/status", "connected" if connected else "disconnected")

    def test_firmware_framebuffer_on_nvidia_only_pc(self):
        self.gpu(0, "0x10de", None, connected=False, render=False)
        self.platform_gpu(1, connected=True)
        self.assertEqual(self.reasons(self.report()), ["nvidia_unsupported"])

    def test_framebuffer_with_unbound_nvidia_and_idle_supported_gpu(self):
        self.gpu(0, connected=False)
        self.gpu(1, "0x10de", None, connected=False, render=False)
        self.platform_gpu(2, connected=True)
        hw = self.report({"graphics": {}, "software_only": True})
        self.assertEqual(hw["status"], "unsupported")
        self.assertEqual(self.reasons(hw)[0], "hybrid_output_unknown")
        self.assertIn("integrated", hw["warnings"][0]["action"])
        self.assertNotIn("nvidia_unsupported", self.reasons(hw))

    def test_older_runner_matches_one_pci_gpu_but_reports_unknown_with_two(self):
        self.gpu(0)
        self.platform_gpu(1, connected=False)
        probe = {"graphics": {"vulkan": "1.3"}, "details": {"vulkan": "Intel UHD"}}
        self.assertEqual(self.report(probe)["gpu"], "Intel UHD (i915 / Vulkan 1.3)")
        self.gpu(2, "0x1002", "amdgpu", connected=False)
        self.assertEqual(self.reasons(self.report(probe)), ["vulkan_unattributed"])
        self.assertIsNone(self.report(probe)["vulkan"])
        self.assertEqual(self.report({**probe, "vendors": {"vulkan": "0x8086"}})["status"], "supported")
        self.assertEqual(self.reasons(self.report({"graphics": {"gl": "3.3"}})), ["vulkan_unavailable"])

    def test_bad_drm_links_do_not_hide_a_healthy_card(self):
        self.gpu(0)
        drm = self.sys / "class/drm"
        for card in ("card1", "card2", "card3"):
            (drm / card).mkdir()
            put(drm / f"{card}-DP-1/status", "connected")
        (drm / "card1/device").symlink_to("device")
        (drm / "card2/device").symlink_to("disappeared")
        orig = Path.resolve
        def resolve(path, **kwargs):
            if path == drm / "card3/device":
                raise PermissionError("sysfs unavailable for this device")
            return orig(path, **kwargs)
        with mock.patch.object(Path, "resolve", resolve):
            hw = self.report({"graphics": {"vulkan": "1.3"}})
        self.assertEqual(hw["status"], "supported")
        self.assertEqual([g["cards"] for g in hw["gpus"]], [["card0"]])

    def test_malformed_nested_profiles_leave_the_service_usable(self):
        self.gpu(0)
        graphics = {"graphics": {"vulkan": "1.3"}}
        for fields in ({"vendors": []}, {"vendors": "Intel"}, {"details": "UHD"},
                       {"vulkan_devices": [42]}, {"graphics": {"vulkan": {}}}):
            self.assertEqual(self.reasons(self.report({**graphics, **fields})), ["graphics_probe_unavailable"])
        hw = self.report({**graphics, "vulkan_devices": [{"vendor": "0x8086", "device": "0x0120",
                                                           "version": "1.3", "name": ["bad"]}]})
        self.assertEqual(hw["gpu"], "Intel (i915 / Vulkan 1.3)")

    def test_virtio_child_is_associated_with_its_pci_function(self):
        pci = self.gpu(0, "0x1af4", "virtio-pci")
        child = pci / "virtio2"
        child.mkdir()
        for node in ("card0", "renderD128"):
            link = self.sys / "class/drm" / node / "device"
            link.unlink()
            link.symlink_to(child)
        hw = self.report()
        self.assertEqual(self.reasons(hw), ["no_hardware_gpu"])
        self.assertEqual(len(hw["gpus"]), 1)
        self.assertEqual(hw["gpus"][0]["render_nodes"], ["renderD128"])

    def test_probe_failure_software_no_icd_and_gl_only_are_distinct(self):
        self.gpu(0)
        for profile, code in ((None, "graphics_probe_unavailable"), ({"graphics": {}}, "no_hardware_gpu"),
                              ({"graphics": {}, "software_only": True}, "software_gpu"),
                              ({"graphics": {"gl": "4.6"}}, "vulkan_unavailable")):
            with self.subTest(code=code):
                self.assertEqual(self.reasons(self.report(profile)), [code])
        (self.dev / "dri/renderD128").unlink()
        self.assertIn("no_hardware_gpu", self.reasons(self.report({"graphics": {"vulkan": "1.3"}})))

    def test_low_memory_and_efi_platform(self):
        self.gpu(0)
        profile = {"graphics": {"vulkan": "1.3"}}
        for mib, severity in ((4095, "unsupported"), (4096, "degraded"), (8191, "degraded"), (8192, "supported")):
            put(self.proc / "meminfo", f"MemTotal: {mib*1024} kB\n")
            hw = self.report(profile)
            self.assertEqual(hw["status"], severity)
            if mib < 8192:
                self.assertIn(f"{mib} MiB", hw["warnings"][0]["summary"])
                self.assertIn("reservations", hw["warnings"][0]["summary"])
        put(self.efi / "fw_platform_size", "32")
        self.assertEqual(self.reasons(self.report(profile)), ["not_uefi"])
        self.efi.rename(self.efi.with_name("other"))
        self.assertFalse(self.report(profile)["uefi"])
        self.assertIsNone(self.report(profile)["secure_boot"])

    def test_runner_subprocess_is_optional_isolated_and_bounded(self):
        run = mock.Mock()
        self.assertIsNone(hardware.runner_probe(self.root, run))
        self.assertIsNone(hardware.runner_probe(None, run))
        run.assert_not_called()
        put(self.root / "runner/hardware.py", "")
        for rc, out in ((1, ""), (0, None), (0, "no json"), (0, "[]"), (0, '{"graphics":null}')):
            run.return_value = subprocess.CompletedProcess([], rc, out)
            self.assertIsNone(hardware.runner_probe(self.root, run))
        run.return_value = subprocess.CompletedProcess([], 0, '{"graphics":{}}')
        self.assertEqual(hardware.runner_probe(self.root, run), {"graphics": {}})
        self.assertIn("runner.hardware", run.call_args.args[0])
        self.assertEqual(run.call_args.kwargs["env"]["PYTHONPATH"], str(self.root))
        self.assertEqual(run.call_args.kwargs["timeout"], 8)
        run.side_effect = subprocess.TimeoutExpired("probe", 8)
        self.assertIsNone(hardware.runner_probe(self.root, run))
        with mock.patch.object(Path, "is_file", side_effect=PermissionError("denied")):
            self.assertIsNone(hardware.runner_probe(self.root, run))
        with mock.patch.object(Path, "resolve", side_effect=RuntimeError("symlink loop")):
            self.assertIsNone(hardware.runner_probe(self.root, run))


class HardwareCheck(ConsoleFixture):
    def setUp(self):
        super().setUp()
        self.roots["etc_root"] = self.root / "etc"
        self.rule = self.roots["etc_root"] / "udev/rules.d/63-couchmix-switch-hidraw.rules"
        put(self.rule, "")

    def test_switch_and_non_switch_hidraw_permissions(self):
        self.rule.unlink()
        rows = {}
        modes = {}
        for n, (hid_id, mode) in enumerate((
                ("0003:057E:2009.0001", "root:input 660"), ("0005:057E:2009.0002", "root:input 660"),
                ("0003:1234:0001.0003", "root:root 600"), ("0003:1234:0001.0004", "root:input 660"))):
            node = self.dev / f"hidraw{n}"
            put(node, "")
            modes[str(node)] = mode
            device = self.sys / "bus/hid/devices" / hid_id
            device.mkdir(parents=True)
            sys_node = self.sys / "class/hidraw" / node.name
            sys_node.mkdir(parents=True)
            (sys_node / "device").symlink_to(device)

        def run(args):
            self.assertEqual(args[:-1], ["stat", "-c", "%U:%G %a"])
            return True, modes[args[-1]]

        def check(label, passed, detail=""):
            rows[label] = passed

        hw_check.pad_checks(self.sys, self.dev, self.roots["etc_root"], run, check, mock.Mock())
        self.assertFalse(rows["Switch hidraw udev rule is installed"])
        for n in (0, 1):
            self.assertTrue(rows[f"Switch HID rumble node {self.dev}/hidraw{n} is root:input 660"])
        self.assertTrue(rows[f"Non-Switch HID node {self.dev}/hidraw2 is root:root 600"])
        self.assertFalse(rows[f"Non-Switch HID node {self.dev}/hidraw3 is root:root 600"])

    def test_platform_gpu_with_no_ram_reading_or_matching_i386_icd(self):
        (self.proc / "meminfo").unlink()
        card = self.sys / "class/drm/card0"
        (card / "device").mkdir(parents=True)
        (card / "device/driver").symlink_to("../../../drivers/simple-framebuffer")
        put(self.sys / "class/drm/card0-HDMI-A-1/status", "connected")
        (self.sys / "class/bluetooth/hci0").mkdir(parents=True)
        with mock.patch.object(hw_check.sound.Wpctl, "state", return_value=([], None)):
            report = hw_check.collect(usr_root=self.usr, home=self.root, run=lambda *a, **kw: (True, ""), **self.roots)
        rows = {r["check"]: r for r in report["checks"]}
        self.assertNotIn("32-bit Mesa Vulkan ICD for this GPU", rows)
        self.assertEqual(rows["Bluetooth adapter"]["level"], "PASS")
        self.assertIn("Paired Bluetooth devices", rows)
        buf = io.StringIO()
        with mock.patch.object(hw_check, "collect", return_value=report), contextlib.redirect_stdout(buf):
            self.assertEqual(hw_check.main([]), 1)
        self.assertIn("GPU platform simple-framebuffer", buf.getvalue())
        self.assertIn("RAM unknown", buf.getvalue())

    def test_cli_report_and_exit_status(self):
        self.gpu(0)
        put(self.usr / "share/vulkan/icd.d/intel_icd.json", '{"ICD":{"library_path":"libvulkan_intel.so"}}')
        put(self.usr / "lib/i386-linux-gnu/libvulkan_intel.so", "")
        self.assertFalse(hw_check.has_i386_icd("i915", self.usr))
        put(self.usr / "share/vulkan/icd.d/intel_hasvk_icd.json", '{"ICD":{"library_path":"libvulkan_intel_hasvk.so"}}')
        put(self.usr / "lib/i386-linux-gnu/libvulkan_intel_hasvk.so", "")
        self.assertTrue(hw_check.has_i386_icd("i915", self.usr))
        self.assertFalse(hw_check.has_i386_icd("amdgpu", self.usr))
        net = self.sys / "class/net/enp1s0"
        put(net / "type", "1")
        (net / "device").mkdir()
        (net / "device/driver").symlink_to("../../../drivers/igc")
        put(self.sys / "bus/pci/devices/0000:00:1f.3/class", "0x048000")
        put(self.sys / "bus/pci/devices/0000:00:1f.3/vendor", "0x8086")
        put(self.proc / "swaps", "/dev/zram0  partition 1048576 1024 100")
        put(self.dev / "uinput", "")
        put(self.usr / "games/steam", "")
        (self.usr / "games/steam").chmod(0o755)
        called = []
        def command(args, timeout=5):
            called.append(args[0])
            if args[0] == "journalctl":
                return True, "Direct firmware load for i915/test.bin failed with error -2"
            if args[0] == "dpkg-query":
                return True, "installed"
            return True, ""
        sink = Sink(4, "hdmi-stereo", "TV")
        profile = {"graphics": {"vulkan": "1.3"}, "details": {"vulkan": "Intel UHD"}}
        with mock.patch.object(hardware, "runner_probe", return_value=profile), mock.patch.object(
                hw_check.sound.Wpctl, "state", side_effect=[([sink], None), ([], None)]):
            report = hw_check.collect(usr_root=self.usr, home=self.root, run=command, **self.roots)
            rows = {r["check"]: r for r in report["checks"]}
            self.assertEqual(rows["No Wi-Fi interface (Ethernet present)"]["level"], "INFO")
            self.assertIn("igc", rows["Ethernet or Wi-Fi interface"]["detail"])
            self.assertEqual(rows["No Bluetooth adapter"]["level"], "INFO")
            self.assertEqual(rows["32-bit Mesa Vulkan ICD for this GPU"]["level"], "PASS")
            self.assertEqual(rows["32-bit Mesa Vulkan ICD for this GPU"]["detail"], "i915")
            self.assertIn("firmware-intel-graphics", rows["Missing firmware"]["detail"])
            self.assertEqual(rows["Hardware Vulkan 1.3 or newer"]["level"], "PASS")
            self.assertIn("gamescope", called)
            buf = io.StringIO()
            with mock.patch.object(hw_check, "collect", return_value=report), contextlib.redirect_stdout(buf):
                self.assertEqual(hw_check.main(["--json"]), 0)
            self.assertEqual(json.loads(buf.getvalue()), report)
            report = hw_check.collect(usr_root=self.usr, home=self.root, run=command, **self.roots)
            rows = {r["check"]: r for r in report["checks"]}
            self.assertIn("firmware-sof-signed", rows["TV audio sink"]["detail"])
            with mock.patch.object(hw_check, "collect", return_value=report), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(hw_check.main([]), 1)
