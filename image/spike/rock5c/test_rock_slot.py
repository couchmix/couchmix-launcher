import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("rock_spike_slot", Path(__file__).with_name("slot.py"))
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)


class RockSlotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.card = Path(tmp.name)
        card_patch = patch.object(slot, "CARD", self.card)
        card_patch.start()
        self.addCleanup(card_patch.stop)
        self.a = "682c9104-38c9-4b24-83a4-ca8f3bcd493d"
        self.b = "0f21dffa-27d4-4408-b609-c83b80be9465"

    @unittest.skipUnless(shutil.which("dtc"), "dtc from device-tree-compiler is required")
    def test_slot_boot_parameters_preserve_vendor_configuration(self):
        path = self.card / "armbianEnv.txt"
        path.write_text("extraargs=cma=256M panic=0\nuser_overlays=couchmix-no-hdmi-cec\nfdtfile=a\nrootdev=UUID=old\n")
        slot.configure_boot(self.card, "B")
        slot.configure_boot(self.card, "B")
        self.assertEqual(path.read_text(), "extraargs=cma=256M panic=10 systemd.crash_action=reboot\nuser_overlays=couchmix-no-hdmi-cec couchmix-spike-watchdog\nfdtfile=a\nrootdev=PARTLABEL=ROOT_B\n")
        self.assertTrue((self.card / "overlay-user/couchmix-spike-watchdog.dtbo").stat().st_size)

    def test_rejects_ambiguous_root(self):
        path = self.card / "armbianEnv.txt"
        for text in ("fdtfile=a\n", "rootdev=a\nrootdev=b\n", "rootdev=a\nextraboardargs=foo\n"):
            path.write_text(text)
            with self.assertRaises(ValueError):
                slot.configure_boot(self.card, "B")
            self.assertEqual(path.read_text(), text)

    @unittest.skipUnless(shutil.which("mkimage"), "mkimage from u-boot-tools is required")
    def test_compiled_selector_uses_gpt_identifiers(self):
        slot.init_card(self.card, self.a, self.b)
        script = (self.card / "boot.scr").read_bytes()
        self.assertEqual(script[:4], bytes.fromhex("27051956"))
        for part_uuid in [self.a, self.b]:
            self.assertIn(part_uuid.encode(), script)
        self.assertNotIn(b"@ROOT_", script)
        self.assertEqual((self.card / "default.env").read_bytes(), b"CMXA")
        self.assertEqual((self.card / "backup.env").read_bytes(), b"CMXA")
        self.assertEqual((self.card / "try.env").read_bytes(), b"CMX-")
        with self.assertRaisesRegex(ValueError, "refusing"):
            slot.init_card(self.card, self.a, self.b)

    def test_refuses_duplicate_root_uuids(self):
        with self.assertRaisesRegex(ValueError, "unique"):
            slot.init_card(self.card, self.a, self.a)
        self.assertEqual(list(self.card.iterdir()), [])

    def test_runtime_rejects_foreign_mounts(self):
        with patch.object(slot, "mounted_partition", side_effect=[("disk1", "ROOT_B"), ("disk2", "COUCHMIX")]):
            with self.assertRaisesRegex(ValueError, "same disk"):
                slot.boot_status()

    def test_records_are_exact(self):
        for data in (b"", b"CMX", b"CMXAB", b"CMX-", b"CMXB"):
            (self.card / "record").write_bytes(data)
            self.assertEqual(slot.read_record(self.card, "record"), {b"CMX-": "clear", b"CMXB": "B"}.get(data))

    def test_trial_arms_other_slot_and_failed_reboot_clears_request(self):
        state = {"running": "A", "default": "A", "pending": "clear", "trial": False}
        def reboot(*_args, **_kwargs):
            self.assertEqual(slot.read_record(self.card, "try.env"), "B")
            raise subprocess.CalledProcessError(1, "reboot")

        with patch.object(slot, "boot_status", return_value=state), patch.object(subprocess, "run", side_effect=reboot):
            with self.assertRaises(subprocess.CalledProcessError):
                slot.run("trial")
        self.assertEqual(slot.read_record(self.card, "try.env"), "clear")

    def test_confirm_keeps_previous_default_and_refuses_pending_trials(self):
        state = {"running": "B", "default": "A", "pending": "A", "trial": True}
        with patch.object(slot, "boot_status", return_value=state):
            with self.assertRaises(ValueError):
                slot.run("confirm")
            state["pending"] = "clear"
            slot.run("confirm")
        self.assertEqual(slot.read_record(self.card, "default.env"), "B")
        self.assertEqual(slot.read_record(self.card, "backup.env"), "A")


if __name__ == "__main__":
    unittest.main()
