import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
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
            # A tagged PC factory image can ship during the image-only rollout.
            # A signed OTA release still takes the key gate above.
            docker = Path(tmp, "docker")
            docker.write_text("#!/bin/sh\necho testing-image-build >&2\nexit 42\n")
            docker.chmod(0o755)
            env.update(COUCHMIX_AB_UPDATES="0", COUCHMIX_AB_VERSION="1.2.3", COUCHMIX_AB_REVISION="a" * 40)
            result = subprocess.run(["bash", ROOT / "image/build.sh", "--board", "x86_64",
                                     "--out", f"{tmp}/out", "--cache", f"{tmp}/cache"],
                                    cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 42, result.stderr)
            self.assertIn("testing-image-build", result.stderr)


class RepairCountry(unittest.TestCase):
    def test_repaired_slot_restores_live_country_and_the_new_boot_config(self):
        from unittest.mock import patch

        data = runpy.run_path(str(ROOT / "image/ab/data.py"))
        with patch.object(sys, "path", [str(ROOT / "system/couchmix_system"), *sys.path]):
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
                with patch.dict(write_cmdline.__globals__, {"PROFILE": tmp + "/absent-profile", "RELEASE": Path(tmp, "release"),
                                                          "CMDLINE": str(config) if pi else tmp + "/absent",
                                                          "ARMBIAN_ENV": str(config), "failed": [], "did": []}):
                    restore(shared, run)
                    self.assertIn("cfg80211.ieee80211_regdom=CA", config.read_text())
            (shared / "wifi-country").write_text("US\nGB")
            with self.assertRaises(ValueError):
                restore(shared, self.fail)
        service = (ROOT / "image/ab/couchmix-wifi-restore.service").read_text()
        self.assertIn("ExecStartPre=/usr/sbin/modprobe cfg80211\n", service)
        self.assertIn("Before=NetworkManager.service\n", service)


@unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
class HostIdentity(unittest.TestCase):
    def test_existing_private_pins_survive_repair_of_inaccessible_and_missing_public_keys(self):
        host_keys = runpy.run_path(str(ROOT / "image/ab/data.py"))["host_keys"]
        with tempfile.TemporaryDirectory() as tmp:
            ssh, etc = Path(tmp, "private"), Path(tmp, "public")
            etc.mkdir(mode=0o755)
            host_keys(ssh, etc)
            public = etc / "ssh_host_ed25519_key.pub"
            pin = public.read_bytes()
            self.assertTrue(pin.startswith(b"ssh-ed25519 "))
            public.unlink()
            public.symlink_to(ssh / public.name)
            (ssh / public.name).unlink()
            host_keys(ssh, etc)
            self.assertEqual(public.read_bytes(), pin)
            self.assertFalse(public.is_symlink())
            self.assertEqual((ssh / public.name).read_bytes(), pin)
            self.assertEqual(ssh.stat().st_mode & 0o777, 0o700)
            for key in etc.glob("*_key"):
                self.assertEqual(key.stat().st_mode & 0o777, 0o600)
                self.assertEqual(key.readlink().parent, ssh)
                self.assertEqual(key.with_suffix(".pub").stat().st_mode & 0o777, 0o644)
