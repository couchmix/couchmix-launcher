"""SM8550 / AYN Odin 2 Portal UEFI GRUB selector, APT policy, and shared-UFS firstboot tests."""
import importlib.util
import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]
SLOT_TOOL = REPO / "image/boards/odin2portal/slot.py"
spec = importlib.util.spec_from_file_location("sm8550_board_slot", SLOT_TOOL)
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)


class Sm8550Selector(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "root"
        self.card = Path(tmp.name) / "esp"
        efi = self.root / slot.EFI_SOURCE
        efi.parent.mkdir(parents=True)
        efi.write_bytes(b"MZ arm64-grub fixture")

    def test_init_card_and_configure_boot_for_shared_ufs_slots(self):
        a = "11111111-2222-3333-4444-555555555555"
        b = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        slot.init_card(self.card, a, b, self.root, root_a_part=19, root_b_part=20)
        self.assertEqual((self.card / "EFI/BOOT/BOOTAA64.EFI").read_bytes(), b"MZ arm64-grub fixture")
        self.assertEqual((self.card / "EFI/BOOT/grub.cfg").read_bytes(),
                         (REPO / "image/boards/sm8550/grub.cfg.in").read_bytes())
        slots = slot.read_env(self.card / slot.STATE_DIR / "slots.cfg")
        self.assertEqual(slots, {"root_a_uuid": a, "root_b_uuid": b, "root_a_part": "19", "root_b_part": "20"})
        self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "grubenv"),
                         {"committed_slot": "A", "trial_slot": ""})
        self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "backup.env"),
                         {"backup_record": "CMXA"})

        boot = self.root / "boot"
        (boot / "dtb-6.18.67-current-sm8550/qcom").mkdir(parents=True)
        (boot / "vmlinuz-6.18.67-current-sm8550").write_bytes(b"kernel")
        (boot / "initrd.img-6.18.67-current-sm8550").write_bytes(b"initrd")
        (boot / "dtb-6.18.67-current-sm8550/qcom/qcs8550-ayn-odin2portal.dtb").write_bytes(b"dtb")
        (self.root / "etc").mkdir(parents=True, exist_ok=True)
        (self.root / "etc/couchmix-release").write_text("BOARD=odin2portal\n")
        slot.configure_boot(boot, "A")
        cfg = (boot / "couchmix-slot.cfg").read_text()
        self.assertIn("root=PARTUUID=$couchmix_root_uuid", cfg)
        self.assertIn("efi=noruntime", cfg)
        self.assertNotIn("fbcon=rotate:", cfg)
        self.assertIn("couchmix.slot=A", cfg)
        self.assertIn("set cmx_dtb=/boot/dtb-6.18.67-current-sm8550/qcom/qcs8550-ayn-odin2portal.dtb", cfg)
        self.assertIn("/boot/dtb-6.18.67-current-sm8550/qcom/qcs8550-ayn-odin2portal-$couchmix_panel.dtb", cfg)
        self.assertIn('devicetree "$cmx_dtb"', cfg)
        # GRUB2 script does not support POSIX && / || inside `if` headers.
        grub_cfg = (REPO / "image/boards/sm8550/grub.cfg.in").read_text()
        self.assertNotIn("&&", grub_cfg)
        self.assertNotIn("||", grub_cfg)
        self.assertNotIn("&&", cfg)
        self.assertNotIn("||", cfg)
        import shutil, subprocess
        if shutil.which("grub-script-check"):
            subprocess.run(["grub-script-check", str(REPO / "image/boards/sm8550/grub.cfg.in")], check=True)
            subprocess.run(["grub-script-check", str(boot / "couchmix-slot.cfg")], check=True)

        slot.set_panel(self.card, "icna3512")
        self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "slots.cfg")["panel"], "icna3512")
        self.assertEqual(slot.read_env(self.card / slot.STATE_DIR / "slots.cfg")["root_a_uuid"], a)
        slot.set_panel(self.card, "default")
        self.assertNotIn("panel", slot.read_env(self.card / slot.STATE_DIR / "slots.cfg"))
        with self.assertRaises(ValueError):
            slot.set_panel(self.card, "unknown-panel")

    def test_boot_status_supports_trailing_ufs_partition_numbers(self):
        a = "11111111-2222-3333-4444-555555555555"
        b = "66666666-7777-8888-9999-aaaaaaaaaaaa"
        slot.init_card(self.card, a, b, self.root, root_a_part=19, root_b_part=20)
        with tempfile.TemporaryDirectory() as sys_tmp:
            disk = Path(sys_tmp) / "sda"
            parts = {}
            for num, label in ((17, "userdata"), (18, "COUCHMIX"), (19, "ROOT_A"), (20, "ROOT_B"), (21, "DATA")):
                p = disk / f"sda{num}"
                p.mkdir(parents=True)
                (p / "partition").write_text(f"{num}\n")
                (p / "uevent").write_text(f"PARTNAME={label}\n")
                (p / "dev").write_text(f"8:{num}\n")
                parts[label] = p
            cmdline = Path(sys_tmp) / "cmdline"
            cmdline.write_text(f"root=PARTUUID={a} couchmix.slot=A efi=noruntime\n")
            uuids = {parts["ROOT_A"]: a, parts["ROOT_B"]: b}
            with patch.object(slot, "CARD", self.card), \
                 patch.object(slot, "CMDLINE", cmdline), \
                 patch.object(slot, "mounted", side_effect=[parts["ROOT_A"], parts["COUCHMIX"]]), \
                 patch.object(slot, "partition_uuid", side_effect=lambda p: uuids[p]):
                info = slot.boot_status()
        self.assertEqual(info, {"running": "A", "default": "A", "trial": False, "pending": "clear"})


class Sm8550BoardRegistration(unittest.TestCase):
    def test_odin2portal_is_manual_only_and_uses_armbian_pins(self):
        sys.path.insert(0, str(REPO / "image"))
        import apt_policy
        import board_matrix
        import publish

        self.assertNotIn("odin2portal", publish.PUBLIC_BOARDS)
        self.assertIn("odin2portal", publish.BOARDS)
        self.assertEqual(board_matrix.matrix(REPO, "odin2portal")["include"], [
            {"board": "odin2portal", "arch": "arm64", "runner": "ubuntu-24.04-arm"}])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            board_matrix.matrix(REPO, "odin2portal", release=True)
        vendor, host, locked, pins = apt_policy.vendor_pins(REPO, "odin2portal")
        self.assertEqual((vendor, host), ("armbian", "apt.armbian.com"))
        self.assertEqual(set(pins), {"linux-image-current-sm8550", "linux-dtb-current-sm8550"})
        self.assertEqual(len(locked), 6)

    def test_firstboot_accepts_trailing_esp_layout_on_shared_ufs_disk(self):
        with patch.object(sys, "path", [str(REPO / "system/couchmix_system"), *sys.path]):
            fb = runpy.run_path(str(REPO / "image/firstboot/couchmix-firstboot"))
        self.assertEqual(fb["layout"](["LAYOUT=ab", "BOARD=odin2portal"]),
                         ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"])
        fake_table = {
            "partitiontable": {
                "label": "gpt",
                "unit": "sectors",
                "sectorsize": 4096,
                "partitions": [
                    {"name": "userdata", "type": "1b81e7e6-f50d-419b-a739-2aamma000001", "start": 1000, "size": 6291456},
                    {"name": "COUCHMIX", "type": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B", "start": 6292456, "size": 32768},
                    {"name": "ROOT_A", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "start": 6325224, "size": 1048576},
                    {"name": "ROOT_B", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "start": 7373800, "size": 1048576},
                    {"name": "DATA", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4", "start": 8422376, "size": 18000000},
                ],
            }
        }
        with patch.object(fb["subprocess"], "check_output", return_value=json.dumps(fake_table).encode()):
            table = fb["partition_table"](Path("/dev/sda"), ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"],
                                          trailing=True, esp=True)
            self.assertEqual(len(table["partitions"]), 5)
            with self.assertRaises(ValueError):
                fb["partition_table"](Path("/dev/sda"), ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"],
                                      trailing=False, esp=False)


if __name__ == "__main__":
    unittest.main()
