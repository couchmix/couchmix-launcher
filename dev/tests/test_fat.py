"""Exercise the flash provisioner with FAT volumes produced and read by external tools."""

import io
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import card, fat


def tool(name):
    # Debian keeps dosfstools and sfdisk outside a normal user's PATH.
    path = Path("/usr/sbin", name)
    return shutil.which(name) or (str(path) if path.is_file() else None)


def run(name, *args, data=None):
    return subprocess.run([tool(name), *args], input=data, capture_output=True, check=True).stdout


class PartitionChecks(unittest.TestCase):
    def test_missing_partition_table(self):
        with self.assertRaisesRegex(Fail, "missing partition table"):
            fat.locate(io.BytesIO(bytes(512)))

    def test_overlapping_partitions(self):
        mbr = bytearray(512)
        for idx, kind in enumerate((0x0c, 0x83)):
            pos = 446 + idx * 16
            mbr[pos + 4] = kind
            struct.pack_into("<II", mbr, pos + 8, 2048 + idx, 1000)
        mbr[510:] = b"\x55\xaa"
        with self.assertRaisesRegex(Fail, "overlapping partitions"):
            fat.locate(io.BytesIO(mbr), 4096 * 512)

    def test_bad_gpt_checksum(self):
        raw = bytearray(1024)
        raw[450] = 0xee
        raw[510:512] = b"\x55\xaa"
        raw[512:520] = b"EFI PART"
        struct.pack_into("<I", raw, 524, 92)
        with self.assertRaisesRegex(Fail, "GPT header checksum"):
            fat.locate(io.BytesIO(raw))


@unittest.skipUnless(all(tool(n) for n in ("mkfs.fat", "mcopy", "mtype", "mdir", "sfdisk")),
                     "requires dosfstools, mtools and sfdisk")
class RealVolumes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.disk = self.base / "disk.img"
        self.vol = self.base / "volume.img"
        self.files = {
            card.PUB: b"ssh-ed25519 test-key\n",
            card.SECRET: b"1234567890abcdef" * 4 + b"\n",
            card.WIFI: b'{"ssid":"My Wifi","psk":"testpassword","hidden":false}\n',
            card.SYSTEM: b"",
        }

    def make_disk(self, bits, marker=b"couchmix-boot 1\n", fill_root=False):
        board = "pi5" if bits == 32 else "rock5c"
        size = (40 if bits == 32 else 32) * 1024 * 1024
        with self.vol.open("wb") as f:
            f.truncate(size)
        run("mkfs.fat", "-F", str(bits), "-n", "bootfs" if bits == 32 else "COUCHMIX", self.vol)
        source = self.base / "data"
        source.write_bytes(b"preserved\n")
        run("mcopy", "-i", self.vol, source, "::config.txt")
        # Occupy the short alias the writer would pick for the public key.
        run("mcopy", "-i", self.vol, source, "::COUCHM~1.PUB")
        if marker is not None:
            source.write_bytes(marker)
            run("mcopy", "-i", self.vol, source, "::" + card.MARKER)
        if fill_root:
            # At 40 MiB mkfs uses 512-byte clusters; the root has 16 slots.
            # Leave just enough space for one file, forcing directory growth.
            for idx in range(9):
                run("mcopy", "-i", self.vol, source, f"::fill{idx}.txt")
        start = 32768 if bits == 16 else 2048
        table = (f"label: gpt\n1: start={start + size // 512}, size=1024, type=L\n"
                 f"2: start={start}, size={size // 512}, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name=COUCHMIX\n"
                 if bits == 16 else f"label: dos\nstart={start},size={size // 512},type=c\n"
                                    f"start={start + size // 512},size=1024,type=83\n")
        with self.disk.open("wb") as f:
            f.truncate(start * 512 + size + 1024 * 1024)
        run("sfdisk", "--quiet", self.disk, data=table.encode("ascii"))
        with self.disk.open("r+b") as disk, self.vol.open("rb") as volume:
            disk.seek(start * 512)
            shutil.copyfileobj(volume, disk)
        return fat.Partition(board, start, size // 512)

    def check_contents(self):
        if tool("fsck.fat"):
            run("fsck.fat", "-n", self.vol)
        names = {line.split("/")[-1] for line in run("mdir", "-b", "-i", self.vol).decode().splitlines()}
        self.assertTrue(self.files.keys() <= names)
        for name, contents in self.files.items():
            self.assertEqual(run("mtype", "-i", self.vol, "::" + name), contents)
        self.assertEqual(run("mtype", "-i", self.vol, "::config.txt"), b"preserved\n")
        self.assertEqual(run("mtype", "-i", self.vol, "::COUCHM~1.PUB"), b"preserved\n")
        self.assertEqual(run("mtype", "-i", self.vol, "::" + card.MARKER), b"couchmix-boot 1\n")

    def test_rock_gpt_fat16_patch_extracted_partition(self):
        expected = self.make_disk(16)
        with self.disk.open("rb") as disk:
            part = fat.locate(disk)
        self.assertEqual(part, expected)
        with self.vol.open("r+b") as vol:
            fat.patch(vol, part, self.files, slice_only=True)
        self.check_contents()

    def test_pi_mbr_fat32_patch_image_and_replace(self):
        expected = self.make_disk(32, fill_root=True)
        with self.disk.open("r+b") as disk:
            part = fat.locate(disk)
            self.assertEqual(part, expected)
            fat.patch(disk, part, self.files)
            # Repeated preparation replaces files, trims chains, and drops a
            # previous image's optional Wi-Fi and sudo flags when omitted.
            self.files = {card.PUB: self.files[card.PUB] * 2048, card.SECRET: b"b" * 64 + b"\n"}
            fat.patch(disk, part, self.files)
            with self.vol.open("wb") as vol:
                disk.seek(part.offset)
                vol.write(disk.read(part.size))
        self.check_contents()
        for name in (card.WIFI, card.SYSTEM):
            with self.assertRaises(subprocess.CalledProcessError):
                run("mtype", "-i", self.vol, "::" + name)

    def test_marker_and_truncation_refusals(self):
        for marker in (None, b"couchmix-boot 10\n"):
            with self.subTest(marker=marker):
                part = self.make_disk(16, marker=marker)
                with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, card.MARKER):
                    fat.locate(disk)
                with self.vol.open("r+b") as volume, self.assertRaisesRegex(Fail, card.MARKER):
                    fat.patch(volume, part, self.files, slice_only=True)
                with self.assertRaises(subprocess.CalledProcessError):
                    run("mtype", "-i", self.vol, "::" + card.SECRET)
                with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, "GPT dimensions"):
                    fat.locate(disk, 2048 * 512)
                self.disk.unlink()
                self.vol.unlink()
