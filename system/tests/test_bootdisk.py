"""Disk-scoped GPT lookup for fstab generation and A/B slot selection."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from couchmix_system import bootdisk


class BootDisk(unittest.TestCase):
    def setUp(self):
        fs = self.enterContext(tempfile.TemporaryDirectory())
        self.sys = Path(fs)
        for disk in ("mmcblk0", "mmcblk1"):
            for n, label in enumerate(("COUCHMIX", "ROOT_A", "ROOT_B", "DATA"), 1):
                part = self.sys / disk / f"{disk}p{n}"
                part.mkdir(parents=True)
                (part / "partition").write_text(str(n))
                (part / "uevent").write_text(f"PARTNAME={label}\n")
        self.root = self.sys / "mmcblk1/mmcblk1p2"
        self.enterContext(patch.object(bootdisk, "device_node", side_effect=lambda p: Path("/dev") / p.name))

    def test_second_flash_does_not_supply_esp_data_fsck_or_inactive_root(self):
        fstab = ("PARTLABEL=ROOT_A / ext4 defaults 0 1\n"
                 "PARTLABEL=COUCHMIX /boot/couchmix-card vfat noauto,umask=0077 0 2\n"
                 "PARTLABEL=DATA /data ext4 noauto,x-systemd.requires=couchmix-grow-data.service 0 0\n"
                 "/data/home /home none bind 0 0\n")
        result = bootdisk.resolved_fstab(fstab, self.root)
        fields = [line.split() for line in result.splitlines()]
        self.assertEqual([row[0] for row in fields], ["/dev/mmcblk1p2", "/dev/mmcblk1p1", "/dev/mmcblk1p4", "/data/home"])
        self.assertEqual(fields[1][3:], ["umask=0077", "0", "2"])
        self.assertEqual(fields[2][3:], ["x-systemd.requires=couchmix-grow-data.service", "0", "0"])
        self.assertEqual(bootdisk.partition(bootdisk.partitions(self.root), "ROOT_B").name, "mmcblk1p3")

    def test_noauto_alone_keeps_valid_mount_options(self):
        line = bootdisk.resolved_fstab("PARTLABEL=DATA /data ext4 noauto 0 2", self.root)
        self.assertEqual(line.split(), ["/dev/mmcblk1p4", "/data", "ext4", "defaults", "0", "2"])

    def test_wrong_slot_missing_or_duplicated_label_on_selected_disk_fails(self):
        with self.assertRaisesRegex(ValueError, "mounted root"):
            bootdisk.resolved_fstab("PARTLABEL=ROOT_B / ext4 defaults 0 1", self.root)
        inactive = self.root.parent / "mmcblk1p3/uevent"
        inactive.write_text("PARTNAME=DATA")
        parts = bootdisk.partitions(self.root)
        for label in ("DATA", "ROOT_B"):
            with self.assertRaisesRegex(ValueError, "expected one"):
                bootdisk.partition(parts, label)
