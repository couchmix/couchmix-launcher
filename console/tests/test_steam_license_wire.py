"""Small synthetic messages built independently with the Schrage PRNG recurrence."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import steam_binary


class LicenseWireTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "licensecache"

    def test_nested_bounds_unknown_fields_and_opaque_footer(self):
        # Two licenses with the same multi-byte ID. Unknown fields include
        # varint, fixed64, length-delimited and fixed32, at both nesting levels.
        data = bytes.fromhex("3f516d45415b5e394f36523a35654c637738743e12ee3c2591df623a357f91e56404223a5d369299f0a8")
        for footer in (data[-4:], b"TEST"):
            content = data[:-4] + footer
            self.path.write_bytes(content)
            self.assertEqual(steam_binary.licensed_packages(self.path, 0xf000002a), {16684})
            self.assertEqual(self.path.read_bytes(), content)

    def test_signed_seed_boundaries(self):
        for accountid, vector in ((0x80000000, "3764662a560e81df9398"),
                                  (0x80000001, "283e777620139df2ccc2"),
                                  (0x7fffffff, "283e777620139df2ccc2"),
                                  (0xffffffff, "3764662a560e81df9398")):
            with self.subTest(accountid=accountid):
                self.path.write_bytes(bytes.fromhex(vector))
                self.assertEqual(steam_binary.licensed_packages(self.path, accountid), {77})

    def test_omitted_package_id_is_anonymous(self):
        self.path.write_bytes(bytes.fromhex("4956457175784a4c2f20bdfb85b1"))
        self.assertEqual(steam_binary.licensed_packages(self.path, 42), {77})

    def test_flags_apply_to_each_grant_and_preserve_unrelated_bits(self):
        def grant(package, flags):
            # All fixture package IDs fit in one byte.
            license = bytes([8, package, 56]) + bytes.fromhex(flags)
            return bytes([18, len(license)]) + license

        # 0x08 expired, 0x20 admin cancellation, 0x400 fraud lock, 0x40000 partner revocation.
        message = (grant(1, "08") + grant(2, "20") + grant(3, "80 08") + grant(4, "80 80 10")
                   + grant(5, "10") + grant(6, "80 04")  # cancelled renewal and expired region restriction
                   + grant(7, "09") + grant(7, "01")     # one of two grants remains active
                   + grant(8, "01") + grant(8, "09"))
        self.path.write_bytes(bytes(b ^ mask for b, mask in zip(message, steam_binary._license_mask(42))) + b"TEST")
        self.assertEqual(steam_binary.licensed_packages(self.path, 42), {5, 6, 7, 8})

    def test_invalid_wire_data(self):
        cases = {
            "bad tag": "2650b1ebfbb1",
            "varint overflow": "2ed0efc6c5ded8bec7a440f198daa1",
            "truncated record": "3458676c9bf3e6d1",
            "field spans next record": "345267c64d5f8693f9cb",
            "unknown wire type": "398ec2f8aa",
            "field number overflow": "a6d0efc6555f8693f9cb",
            "package ID overflow": "345667c6c5ded82e9989fcc0",
            "failed license list": "2e52b1ebfbb1",
            "wrong package ID type": "345265469bf3e6d1",
            "wrong flags type": "3454670b7f5e54455354",
            "flags exceed uint32": "3458670b7dded8bec73454455354",
            "truncated unknown field": "2e5175399bf3e6d1",
            "footer only": "00000000",
        }
        for kind, vector in cases.items():
            with self.subTest(kind=kind):
                self.path.write_bytes(bytes.fromhex(vector))
                with self.assertRaises(ValueError):
                    steam_binary.licensed_packages(self.path, 0xf000002a)

    def test_bounds_before_decoding(self):
        self.path.write_bytes(bytes.fromhex("495645714d3786e39982"))
        for accountid in (-1, 1 << 32):
            with self.assertRaises(ValueError):
                steam_binary.licensed_packages(self.path, accountid)
        with self.path.open("wb") as f:
            f.truncate(steam_binary.MAX_RECORD + 1)
        with self.assertRaises(ValueError):
            steam_binary.licensed_packages(self.path, 42)
