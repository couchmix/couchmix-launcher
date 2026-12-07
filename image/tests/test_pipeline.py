"""Fast checks for the image's shared installation/boot contract."""
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "system"))
from couchmix_system.installer import write_boot_config

POLICY = runpy.run_path(str(REPO / "image/check-hardware-policy.py"))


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
        packages = set(raw.splitlines())
        required = {"steam-installer", "shim-signed", "grub-efi-amd64-signed", "linux-image-amd64",
                    "mesa-vulkan-drivers", "mesa-vulkan-drivers:i386", "gamescope", "cog", "love",
                    "systemd-zram-generator", "passt", "libnftables1", "iproute2", "amd64-microcode",
                    "intel-microcode", "firmware-amd-graphics", "firmware-intel-graphics", "firmware-intel-misc",
                    "firmware-sof-signed", "firmware-intel-sound", "alsa-ucm-conf", "alsa-topology-conf",
                    "firmware-atheros", "firmware-brcm80211", "firmware-iwlwifi", "firmware-mediatek",
                    "firmware-realtek", "firmware-misc-nonfree", "mesa-va-drivers", "intel-media-va-driver"}
        self.assertEqual(required - packages, set())
        forbidden = {"steam-devices", "nvidia-driver", "nvidia-kernel-dkms", "nvidia-open-kernel-dkms",
                     "firmware-nvidia-graphics"}
        self.assertEqual(forbidden & packages, set())
        for line in (steps.parent / "couchmix.list").read_text().splitlines():
            self.assertEqual(set(line.split()[3:]), {"main", "contrib", "non-free-firmware"})
        godot = (REPO / "console/pi/godot.sh").read_text()
        self.assertRegex(godot, r"(?m)^sha512=[a-f0-9]{128}$")

    def test_migrate_only_managed_sources_including_mmdebstrap_blank_lines(self):
        console = REPO / "console"
        desired = (console / "pi/couchmix.list").read_text()
        legacy = desired.replace(" non-free-firmware", " non-free non-free-firmware")
        with tempfile.TemporaryDirectory() as tmp:
            etc = Path(tmp) / "etc"
            main = etc / "apt/sources.list"
            extra = etc / "apt/sources.list.d/couchmix.list"
            extra.parent.mkdir(parents=True)
            def configure():
                subprocess.run(["bash", "-ec", 'CONSOLE=$1; . "$1/pi/steps/packages.sh"; '
                                'sudo() { "$@"; }; configure_package_sources "$2"', "test", console, etc], check=True)

            # A stock Debian installation may explicitly enable non-free.
            main.write_text(legacy)
            extra.write_text(legacy)
            configure()
            self.assertEqual(main.read_text(), legacy)
            self.assertEqual(extra.read_text(), desired)
            # A locally edited extra source also belongs to its operator.
            extra.write_text("# custom\n" + legacy)
            configure()
            self.assertEqual(extra.read_text(), "# custom\n" + legacy)

            (etc / "couchmix-release").touch()
            main.write_text(legacy.replace("\n", "\n\n"))
            extra.write_text(legacy)
            configure()
            configure()
            self.assertEqual(main.read_text(), desired)
            self.assertFalse(extra.exists())
            main.write_text("# operator edit\n" + legacy)
            configure()
            self.assertEqual(main.read_text(), "# operator edit\n" + legacy)
            self.assertEqual(extra.read_text(), desired)

    def test_package_audit_checks_sections_dkms_and_multiarch_payloads(self):
        def package(name, section="libs", status="install ok installed"):
            name, _, arch = name.partition(":")
            return f"Package: {name}\nArchitecture: {arch or 'amd64'}\nSection: {section}\nStatus: {status}\n\n"
        valid = "".join(package(name) for name in POLICY["REQUIRED"])
        check = POLICY["check_packages"]
        check(valid + package("removed-dkms", status="deinstall ok config-files"))
        for name, section in [("unlisted-driver", "non-free/libs"), ("dkms", "kernel"),
                              ("future-driver-dkms", "kernel"), ("firmware-nvidia-graphics", "non-free-firmware/kernel")]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                check(valid + package(name, section))
        with self.assertRaisesRegex(ValueError, "mesa-vulkan-drivers:i386"):
            check(valid.replace(package("mesa-vulkan-drivers:i386"), ""))

    def test_source_audit_reads_active_list_and_deb822_components(self):
        with tempfile.TemporaryDirectory() as tmp:
            apt = Path(tmp)
            (apt / "sources.list.d").mkdir()
            (apt / "sources.list").write_text("deb [arch=amd64,i386] https://example.invalid trixie main contrib non-free-firmware # non-free\n")
            sources = apt / "sources.list.d/local.sources"
            sources.write_text("Types: deb\nEnabled: no\nComponents: non-free\n")
            check = POLICY["check_sources"]
            check(apt)
            with sources.open("a") as stream:
                stream.write("\nTypes: deb\nComponents: main\n non-free\n")
            with self.assertRaisesRegex(ValueError, "non-free"):
                check(apt)
            sources.unlink()
            (apt / "sources.list.d/local.list").write_text("deb-src https://example.invalid trixie main non-free\n")
            with self.assertRaisesRegex(ValueError, "non-free"):
                check(apt)

    def test_microcode_only_counts_nonempty_files_in_early_archives(self):
        def unpack(args, check):
            root = Path(args[2])
            for archive, name, data in [("early", "AuthenticAMD", b"amd"),
                                        ("early2", "GenuineIntel", b""),
                                        ("main", "GenuineIntel", b"too late")]:
                path = root / archive / "kernel/x86/microcode" / (name + ".bin")
                path.parent.mkdir(parents=True)
                path.write_bytes(data)
        with patch("subprocess.run", side_effect=unpack), self.assertRaisesRegex(ValueError, "early GenuineIntel"):
            POLICY["check_microcode"](Path("initrd.img-test"))

    def test_invalid_board_fails_before_build(self):
        result = subprocess.run([REPO / "image/build.sh", "--board", "invalid"], capture_output=True)
        self.assertEqual(result.returncode, 2)

    def test_image_includes_quick_menu_runtime(self):
        # Inspect the actual mmdebstrap arguments without building a rootfs.
        args = subprocess.check_output(["bash", "-c",
            'mmdebstrap() { printf "%s\\n" "$@"; }; source "$0" /unused',
            REPO / "image/base.sh"], text=True).splitlines()
        include = next(arg.removeprefix("--include=") for arg in args if arg.startswith("--include="))
        self.assertTrue({"layer-shell-qt", "qml6-module-org-kde-layershell", "wayland-utils"} <= set(include.split(",")))
        for entry in ("image/customize.sh", "console/pi/setup.sh"):
            steps = (REPO / entry).read_text().splitlines()
            self.assertIn("step_input_group", steps)
            self.assertIn("step_launcher", steps)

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

    def test_image_customization_runs_every_shared_provisioning_step(self):
        steps_dir = REPO / "console/pi/steps"
        defined = set()
        for path in sorted(steps_dir.glob("*.sh")):
            defined.update(re.findall(r"(?m)^([a-z0-9_]+)\(\)\s*\{", path.read_text()))
        defined = {name for name in defined if name.startswith("step_")}

        def invoked(path):
            return re.findall(r"(?m)^(step_[a-z0-9_]+)\s*$", path.read_text())

        setup_steps = invoked(REPO / "console/pi/setup.sh")
        image_steps = invoked(REPO / "image/customize.sh")
        device_only = {"step_packages", "step_restart_services"}

        self.assertEqual(set(setup_steps), defined,
                         "console/pi/setup.sh must invoke every defined step_* function")
        self.assertEqual(len(setup_steps), len(set(setup_steps)))
        self.assertEqual(len(image_steps), len(set(image_steps)))
        expected_image_steps = [step for step in setup_steps if step not in device_only]
        self.assertEqual(image_steps, expected_image_steps,
                         "image/customize.sh must invoke every shared setup.sh step in the same order")
        self.assertIn("step_switch_hidraw", image_steps)

        customize_text = (REPO / "image/customize.sh").read_text()
        sourced = re.search(r"for part in ([^;]+); do", customize_text)
        self.assertIsNotNone(sourced)
        expected_parts = {p.stem for p in steps_dir.glob("*.sh")} - {"lib", "packages", "dev"}
        self.assertEqual(set(sourced.group(1).split()), expected_parts)

    def test_switch_hidraw_rule_and_isolation_limit_hidraw_permissions(self):
        devices_sh = REPO / "console/pi/steps/devices.sh"
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "63-couchmix-switch-hidraw.rules"
            script = """
set -euo pipefail
. "$1"
live() { return 1; }
say() { :; }
sudo() {
  if [ "$1" = tee ] && [ "$2" = /etc/udev/rules.d/63-couchmix-switch-hidraw.rules ]; then
    cat > "$OUT"
  else
    echo "unexpected sudo call: $*" >&2
    return 1
  fi
}
step_switch_hidraw
"""
            subprocess.run(["bash", "-c", script, "test", str(devices_sh)],
                           check=True, env={"OUT": str(out), "PATH": "/usr/bin:/bin"})
            switch_lines = [ln.strip() for ln in out.read_text().splitlines()
                            if ln.strip() and not ln.strip().startswith("#")]
        self.assertEqual(switch_lines, [
            'ACTION!="remove", SUBSYSTEM=="hidraw", SUBSYSTEMS=="hid", '
            'KERNELS=="0005:057E:*|0003:057E:*", ENV{COUCHMIX_SWITCH_HIDRAW}="1", '
            'OWNER:="root", GROUP:="input", MODE:="0660"'
        ])

        hide_rules = [ln.strip() for ln in (REPO / "console/pi/udev/72-couchmix-hide-real-pads.rules").read_text().splitlines()
                      if ln.strip() and not ln.strip().startswith("#")]
        hidraw_rules = [ln for ln in hide_rules if 'SUBSYSTEM=="hidraw"' in ln]
        self.assertEqual(hidraw_rules, [
            'SUBSYSTEM=="hidraw", ENV{COUCHMIX_SWITCH_HIDRAW}=="1", '
            'ENV{ID_SEAT}="seat-couchmix-input", TAG-="uaccess", GOTO="couchmix_pad_end"',
            'SUBSYSTEM=="hidraw", ENV{ID_SEAT}="seat-couchmix-input", TAG-="uaccess", '
            'OWNER:="root", GROUP:="root", MODE:="0600"',
        ])

        for audit in (REPO / "image/inside.sh", REPO / "image/check-rootfs.sh"):
            self.assertIn("63-couchmix-switch-hidraw.rules", audit.read_text(), str(audit))
