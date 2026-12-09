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
        path.write_text("extraargs=cma=256M panic=0 oops=continue\nuser_overlays=couchmix-no-hdmi-cec\nfdtfile=a\nrootdev=UUID=old\n")
        slot.configure_boot(self.card, "B")
        slot.configure_boot(self.card, "B")
        self.assertEqual(path.read_text(), "extraargs=cma=256M panic=10 oops=panic systemd.crash_action=reboot\nuser_overlays=couchmix-no-hdmi-cec couchmix-spike-watchdog\nfdtfile=a\nrootdev=PARTLABEL=ROOT_B\n")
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
        (self.card / "default.env").write_bytes(b"CMXA")
        state = {"running": "A", "default": "A", "pending": "clear", "trial": False}
        def reboot(*_args, **_kwargs):
            self.assertEqual(slot.read_record(self.card, "try.env"), "B")
            raise subprocess.CalledProcessError(1, "reboot")

        with patch.object(slot, "boot_status", return_value=state), patch.object(subprocess, "run", side_effect=reboot):
            with self.assertRaises(subprocess.CalledProcessError):
                slot.run("trial")
        self.assertEqual(slot.read_record(self.card, "try.env"), "clear")

    def test_torn_default_is_healed_without_overwriting_the_only_good_copy(self):
        state = {"running": "B", "default": "A", "pending": "clear", "trial": True}
        (self.card / "default.env").write_bytes(b"CMX")
        baseline = self.card / "backup.env"
        baseline.write_bytes(b"CMXA")
        publish = slot.write_record
        changes = []
        def log(card, name, value):
            changes.append((name, value))
            publish(card, name, value)
        with patch.object(slot, "boot_status", return_value=state), patch.object(slot, "write_record", side_effect=log):
            slot.run("confirm")
        self.assertEqual(changes, [("default.env", "A"), ("default.env", "B")])
        self.assertEqual(baseline.read_bytes(), b"CMXA")

    def test_confirm_leaves_an_already_current_backup_in_place(self):
        state = {"running": "B", "default": "A", "pending": "clear", "trial": True}
        for name in ("default.env", "backup.env"):
            slot.write_record(self.card, name, "A")
        with (patch.object(slot, "boot_status", return_value=state),
              patch.object(slot, "write_record", wraps=slot.write_record) as write):
            slot.run("confirm")
        write.assert_called_once_with(self.card, "default.env", "B")

    def test_missing_or_torn_pending_can_be_rearmed_but_a_valid_trial_is_preserved(self):
        slot.write_record(self.card, "default.env", "A")
        for pending in (None, b"CMX", b"CMXAB", b"CMXB"):
            path = self.card / "try.env"
            path.unlink(missing_ok=True)
            if pending:
                path.write_bytes(pending)
            state = {"running": "A", "default": "A", "pending": slot.read_record(self.card, "try.env"), "trial": False}
            with (patch.object(slot, "boot_status", return_value=state),
                  patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(-15, "systemctl")) as reboot):
                if pending == b"CMXB":
                    with self.assertRaisesRegex(ValueError, "already"):
                        slot.run("trial")
                    reboot.assert_not_called()
                else:
                    slot.run("trial")
                    reboot.assert_called_once_with(["/usr/bin/systemctl", "--no-block", "reboot"], check=True)
            self.assertEqual(path.read_bytes(), b"CMXB")

    def test_confirm_keeps_previous_default_and_refuses_pending_trials(self):
        (self.card / "default.env").write_bytes(b"CMXA")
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
