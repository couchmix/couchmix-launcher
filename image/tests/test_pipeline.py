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
