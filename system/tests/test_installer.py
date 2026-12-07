import unittest
from unittest.mock import patch

from couchmix_system.installer import Installer, eligible_disks


def disk(path, tran, *, mounts=(), rm=False, ro=False):
    return dict(path="/dev/" + path, tran=tran, type="disk", model="Disk", rm=rm, ro=ro, size=256 << 30,
                diskseq="1", **{"maj:min": "259:0"}, children=[dict(mountpoints=mounts)])


class InstallTests(unittest.TestCase):
    def test_boot_and_busy_disks_excluded(self):
        root = disk("sda", "usb", mounts=["/", "/boot/efi"])
        targets = [disk("nvme0n1", "nvme"), disk("sdb", "sata")]
        denied = [disk("sdc", "usb"), disk("sdd", "sata", rm=True), disk("sde", "sata", ro=True),
                  disk("sdf", "ata", mounts=["[SWAP]"]), disk("vdx", None)]
        eligible = eligible_disks([root, *targets, *denied])
        self.assertEqual([d["path"] for d in eligible], [d["path"] for d in targets])
        for root in [disk("sda", "sata", mounts=["/"]), disk("sda", "usb")]:
            self.assertEqual(eligible_disks([root, *targets]), [])

    @patch("couchmix_system.installer.disks", return_value=[{"path": "/dev/nvme0n1", "id": "one"}])
    def test_confirmation_and_disk_identity(self, scan):
        installer = Installer(lambda: None)
        for msg in [{}, {"target": "/dev/nvme0n1", "confirm": True}, {"target": "/dev/sda", "confirm": True},
                    {"target": "/dev/nvme0n1", "confirm": "yes"},
                    {"target": "/dev/nvme0n1", "id": "stale", "confirm": True}]:
            self.assertFalse(installer.start(msg)["ok"])
        self.assertEqual(installer.wire()["phase"], "ready")
