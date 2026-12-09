import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ReleaseGuard(unittest.TestCase):
    def test_real_tag_with_placeholder_keys_stops_before_building_or_downloading(self):
        signers = ROOT / "image/update-keys/update-signers"
        if "PLACEHOLDER" not in signers.read_text():
            self.skipTest("owner keys already provisioned")
        with tempfile.TemporaryDirectory() as tmp:
            git = Path(tmp, "git")
            git.write_text("#!/bin/sh\n[ \"$1\" = tag ] || exit 1\necho v1.2.3\n")
            git.chmod(0o755)
            env = {**os.environ, "PATH": tmp + os.pathsep + os.environ["PATH"], "COUCHMIX_AB_UPDATES": "1"}
            env.pop("COUCHMIX_AB_SIGNERS", None)
            result = subprocess.run(["bash", ROOT / "image/build.sh", "--out", f"{tmp}/out",
                                     "--cache", f"{tmp}/cache"], cwd=ROOT, env=env,
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("placeholder", result.stderr.lower())
            self.assertFalse(Path(tmp, "out").exists())


class RepairCountry(unittest.TestCase):
    def test_repaired_slot_restores_live_country_and_the_new_boot_config(self):
        import runpy
        from unittest.mock import patch

        data = runpy.run_path(str(ROOT / "image/ab/data.py"))
        wifi = runpy.run_path(str(ROOT / "system/root/couchmix-wifi-country"))
        restore = data["restore_country"]
        write_cmdline = wifi["write_cmdline"]
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp, "system")
            shared.mkdir()
            (shared / "wifi-country").write_text("CA\n")
            for pi in (True, False):
                config = Path(tmp, "cmdline.txt" if pi else "armbianEnv.txt")
                config.write_text("root=PARTLABEL=ROOT_B\n" if pi else "extraargs=panic=10\n")
                def run(command, check):
                    self.assertTrue(check)
                    self.assertEqual(command, ["/usr/local/libexec/couchmix-wifi-country", "CA"])
                    write_cmdline(command[1])
                with patch.dict(write_cmdline.__globals__, {"CMDLINE": str(config) if pi else tmp + "/absent",
                                                          "ARMBIAN_ENV": str(config), "failed": [], "did": []}):
                    restore(shared, run)
                    self.assertIn("cfg80211.ieee80211_regdom=CA", config.read_text())
            (shared / "wifi-country").write_text("US\nGB")
            with self.assertRaises(ValueError):
                restore(shared, self.fail)
