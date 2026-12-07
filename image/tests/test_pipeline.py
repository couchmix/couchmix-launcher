"""Fast checks for the image's shared installation/boot contract."""
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
import uuid

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "system"))
from couchmix_system.installer import write_boot_config


class ImageTests(unittest.TestCase):
    def test_generated_config_uses_target_id_in_each_boot_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, esp = Path(tmp) / "root", Path(tmp) / "esp"
            (root / "etc").mkdir(parents=True)
            (root / "boot").mkdir()
            (root / "boot/vmlinuz-test").touch()
            (root / "boot/initrd.img-test").touch()
            rid, eid = (str(uuid.uuid4()) for _ in range(2))
            write_boot_config(root, esp, rid, eid)
            self.assertIn("PARTUUID=" + eid, (root / "etc/fstab").read_text())
            for vendor in ("BOOT", "debian"):
                self.assertIn(rid, (esp / "EFI" / vendor / "grub.cfg").read_text())
            config = (root / "boot/grub/grub.cfg").read_text()
            self.assertIn("root=UUID=" + rid, config)
            self.assertRegex(config, r"console=ttyS0,115200n8 console=tty0\n")
            self.assertIn("initrd /boot/initrd.img-test", config)

    def test_package_configuration_and_platform(self):
        steps = REPO / "console/pi/steps"
        raw = subprocess.check_output(["bash", "-c",
            '. "$1"; printf "%s\\n" "${PKGS_CONSOLE[@]}"', "test", str(steps / "packages.sh")], text=True)
        self.assertTrue({"steam-installer", "shim-signed", "grub-efi-amd64-signed", "linux-image-amd64",
                         "mesa-vulkan-drivers:i386", "gamescope", "cog", "love", "systemd-zram-generator",
                         "passt", "libnftables1", "iproute2"}.issubset(raw.splitlines()))
        self.assertNotIn("steam-devices", raw.splitlines())
        godot = (REPO / "console/pi/godot.sh").read_text()
        self.assertRegex(godot, r"(?m)^sha512=[a-f0-9]{128}$")

    def test_invalid_board_fails_before_build(self):
        result = subprocess.run([REPO / "image/build.sh", "--board", "invalid"], capture_output=True)
        self.assertEqual(result.returncode, 2)

    def test_game_network_modules_present_in_each_kernel(self):
        check = runpy.run_path(str(REPO / "image/check-network-modules.py"))["check"]
        modules = "tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit".split()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "etc/modules-load.d").mkdir(parents=True)
            (root / "etc/modules-load.d/couchmix-network.conf").write_text("\n".join(modules))
            (root / "boot").mkdir()
            for version in ("kernel-a", "kernel-b"):
                kernel = root / "usr/lib/modules" / version
                (kernel / "kernel").mkdir(parents=True)
                (root / "boot" / f"config-{version}").write_text("CONFIG_NF_TABLES_INET=y\nCONFIG_NF_CONNTRACK_MARK=y\n")
                (kernel / "modules.builtin").write_text("kernel/drivers/net/tun.ko\n")
                for module in modules[1:]:
                    (kernel / "kernel" / f"{module}.ko.xz").touch()
            check(root)
            (kernel / "kernel/nft_connlimit.ko.xz").unlink()
            with self.assertRaisesRegex(ValueError, "kernel-b.*nft_connlimit"):
                check(root)

    def test_image_customization_runs_every_shared_provisioning_step(self):
        steps_dir = REPO / "console/pi/steps"
        defined = set()
        for path in sorted(steps_dir.glob("*.sh")):
            defined.update(re.findall(r"(?m)^([a-z0-9_]+)\(\)\s*\{", path.read_text()))
        defined = {name for name in defined if name.startswith("step_")}

        def invoked(path):
            return re.findall(r"(?m)^(step_[a-z0-9_]+)\s*$", path.read_text())

        setup_steps = invoked(REPO / "console/pi/setup.sh")
        image_steps = invoked(REPO / "image/customize.sh")
        device_only = {"step_packages", "step_restart_services"}

        self.assertEqual(set(setup_steps), defined,
                         "console/pi/setup.sh must invoke every defined step_* function")
        self.assertEqual(len(setup_steps), len(set(setup_steps)))
        self.assertEqual(len(image_steps), len(set(image_steps)))
        expected_image_steps = [step for step in setup_steps if step not in device_only]
        self.assertEqual(image_steps, expected_image_steps,
                         "image/customize.sh must invoke every shared setup.sh step in the same order")
        self.assertIn("step_switch_hidraw", image_steps)

        customize_text = (REPO / "image/customize.sh").read_text()
        sourced = re.search(r"for part in ([^;]+); do", customize_text)
        self.assertIsNotNone(sourced)
        expected_parts = {p.stem for p in steps_dir.glob("*.sh")} - {"lib", "packages", "dev"}
        self.assertEqual(set(sourced.group(1).split()), expected_parts)

    def test_switch_hidraw_rule_and_isolation_limit_hidraw_permissions(self):
        devices_sh = REPO / "console/pi/steps/devices.sh"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "63-couchmix-switch-hidraw.rules"
            script = """
set -euo pipefail
. "$1"
live() { return 1; }
say() { :; }
sudo() {
  if [ "$1" = tee ] && [ "$2" = /etc/udev/rules.d/63-couchmix-switch-hidraw.rules ]; then
    cat > "$OUT"
  else
    echo "unexpected sudo call: $*" >&2
    return 1
  fi
}
step_switch_hidraw
"""
            subprocess.run(["bash", "-c", script, "test", str(devices_sh)],
                           check=True, env={"OUT": str(out), "PATH": "/usr/bin:/bin"})
            switch_lines = [ln.strip() for ln in out.read_text().splitlines()
                            if ln.strip() and not ln.strip().startswith("#")]
        self.assertEqual(switch_lines, [
            'ACTION!="remove", SUBSYSTEM=="hidraw", SUBSYSTEMS=="hid", '
            'KERNELS=="0005:057E:*|0003:057E:*", ENV{COUCHMIX_SWITCH_HIDRAW}="1", '
            'OWNER:="root", GROUP:="input", MODE:="0660"'
        ])

        hide_rules = [ln.strip() for ln in (REPO / "console/pi/udev/72-couchmix-hide-real-pads.rules").read_text().splitlines()
                      if ln.strip() and not ln.strip().startswith("#")]
        hidraw_rules = [ln for ln in hide_rules if 'SUBSYSTEM=="hidraw"' in ln]
        self.assertEqual(hidraw_rules, [
            'SUBSYSTEM=="hidraw", ENV{COUCHMIX_SWITCH_HIDRAW}=="1", '
            'ENV{ID_SEAT}="seat-couchmix-input", TAG-="uaccess", GOTO="couchmix_pad_end"',
            'SUBSYSTEM=="hidraw", ENV{ID_SEAT}="seat-couchmix-input", TAG-="uaccess", '
            'OWNER:="root", GROUP:="root", MODE:="0600"',
        ])

        for audit in (REPO / "image/inside.sh", REPO / "image/check-rootfs.sh"):
            self.assertIn("63-couchmix-switch-hidraw.rules", audit.read_text(), str(audit))
