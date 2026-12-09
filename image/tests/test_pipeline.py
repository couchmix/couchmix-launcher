#!/usr/bin/env python3
"""The image pipeline's scripts, read rather than run: no Docker needed.

  python3 -m unittest discover -s image/tests        (from the repo root)

setup.sh and image/customize.sh share console/pi/steps; these check they
still agree (every step, in the same order, the development console's own
left out of the image), that the image lays the code out as deploy.sh does,
that every board profile is pinned with SHA-256, that GPT /
Rockchip U-Boot sectors are protected, that image mode won't run on a
console, that the image ships developer mode off for its boot unit to
turn on at the first boot, and that the ROCK 5C image gets a FAT partition
for the card's files (image/card-part.sh, run on a made-up image where
sfdisk, sgdisk and mkfs.fat are). The image itself is checked by
image/check-rootfs.sh and image/test-firstboot.sh.
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STEPS = os.path.join(REPO, "console", "pi", "steps")


def read(*path):
    with open(os.path.join(REPO, *path)) as f:
        return f.read()


def defined(name):
    """The step_* functions a step file defines, in order."""
    return re.findall(r"^(step_\w+)\(\) \{", read("console", "pi", "steps", name), re.M)


def called(text):
    """The step_* calls in a script, in order (lines that are only a call)."""
    return re.findall(r"^(step_\w+)$", text, re.M)


def excludes(text, dest):
    """The --exclude patterns of the rsync that copies to DEST/ (couchmix-console, say)."""
    for line in text.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("rsync") and f"{dest}/" in line:
            return sorted(p.strip("'\"") for p in re.findall(r"--exclude\s+(\S+)", line))
    raise AssertionError(f"no rsync to {dest}/")


class Steps(unittest.TestCase):
    def setUp(self):
        self.files = sorted(f for f in os.listdir(STEPS) if f.endswith(".sh") and f != "lib.sh")
        shared = {"step_device_groups", "step_session_boot"}
        self.all = [s for f in self.files for s in defined(f) if s not in shared]
        assembled = called(read("image", "assemble.sh"))
        self.assertTrue(shared <= set(assembled))
        self.dev = defined("dev.sh")
        self.setup = called(read("console", "pi", "setup.sh"))
        self.image = called(read("image", "customize.sh"))

    def test_setup_runs_every_step_once(self):
        self.assertEqual(sorted(self.setup), sorted(self.all))
        self.assertEqual(len(self.setup), len(set(self.setup)))

    def test_the_image_runs_every_step_but_the_development_consoles(self):
        self.assertTrue(self.dev)
        self.assertEqual(sorted(self.image), sorted(s for s in self.all if s not in self.dev))

    def test_in_the_same_order(self):
        self.assertEqual(self.image, [s for s in self.setup if s not in self.dev])

    def test_both_source_every_step_file(self):
        names = [f[:-3] for f in self.files]
        for script, want in ((read("console", "pi", "setup.sh"), names),
                             (read("image", "customize.sh"), [n for n in names if n != "dev"])):
            self.assertIn('/lib.sh"', script)
            m = re.search(r"^for f in ([\w ]+); do$", script, re.M)
            self.assertEqual(sorted(m.group(1).split()), sorted(want))

    def test_the_steps_dont_touch_ssh_or_sudo(self):
        """The dev Pi runs these: nothing in them may stop SSH or change
        sudo. (The image's own SSH and sudo changes are customize.sh's.)"""
        for f in self.files + ["lib.sh"]:
            text = read("console", "pi", "steps", f)
            code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
            for bad in (r"\bssh(d)?(\.service|\.socket)?\b.*\b(stop|disable|mask)\b",
                        r"\b(stop|disable|mask)\b.*\bssh", r"sudoers", r"gpasswd", r"deluser"):
                self.assertIsNone(re.search(bad, code), f"{f}: {bad}")

    def test_no_raspi_config_in_steps(self):
        """Autologin is configured directly via systemd getty@tty1 drop-in so
        Pi 5 and ROCK 5C share the exact session setup."""
        for f in self.files + ["lib.sh"]:
            code = "\n".join(l for l in read("console", "pi", "steps", f).splitlines()
                             if not l.lstrip().startswith("#"))
            self.assertNotIn("raspi-config", code, f)

    def test_only_setup_sh_marks_a_dev_console(self):
        """setup.sh's console keeps developer mode on for good (the dev Pi
        must never lose SSH or sudo); the image's can turn it off, and so
        can a console from the image that setup.sh runs on (deploy.sh, in
        developer mode)."""
        text = read("console", "pi", "steps", "helpers.sh")
        self.assertRegex(text, r'if image_console; then\n(\s+echo .*\n)?\s+sudo sh "\$install" "\$CM_USER"\n'
                               r'\s+elif live; then\n\s+sudo sh "\$install" "\$CM_USER" --setup-sh\n'
                               r'\s+else\n\s+sh "\$install" "\$CM_USER"\n')
        self.assertEqual(text.count("--setup-sh"), 2, "the call, and its comment")
        lib = read("console", "pi", "steps", "lib.sh")
        self.assertIn("image_console() { live && [ -f /etc/couchmix-release ]; }", lib)
        self.assertIn("cat > /etc/couchmix-release", read("image", "customize.sh"), "only the image writes it")
        for f in self.files:
            if f != "lib.sh":
                self.assertNotIn("couchmix-release", read("console", "pi", "steps", f), f"{f}: lib.sh says what it is")

    def test_an_image_console_leaves_developer_modes_own_to_it(self):
        """setup.sh there: the reboot fallback's dry run is developer
        mode's extras', which off takes away."""
        self.assertIn("if live && ! image_console; then", read("console", "pi", "steps", "session.sh"))

    def test_setup_waits_for_apts_lock(self):
        text = read("console", "pi", "steps", "packages.sh")
        body = text[text.index("step_packages() {"):]
        self.assertEqual(len(re.findall(r'apt-get "\$\{APT_LOCK\[@\]\}"', body)), 2)

    def test_deploy_checks_the_board_and_userspace_before_copying(self):
        deploy = read("console", "pi", "deploy.sh")
        self.assertLess(deploy.index("require_arm_console"), deploy.index("rsync -az"))
        with tempfile.TemporaryDirectory() as tmp:
            dpkg = Path(tmp, "dpkg")
            dpkg.write_text('#!/bin/sh\ntest "$1" = --print-architecture && echo "$TEST_ARCH"\n')
            dpkg.chmod(0o755)
            for arch, board, ok in (("arm64", "pi5", True), ("arm64", "rock5c", True),
                                    ("arm64", "unknown", False), ("armhf", "pi5", False)):
                with self.subTest(arch=arch, board=board):
                    env = {**os.environ, "CM_BOARD": board, "TEST_ARCH": arch,
                           "PATH": tmp + os.pathsep + os.environ["PATH"]}
                    rc = subprocess.run(["bash", "-ec", f'. "{STEPS}/lib.sh"; require_arm_console'],
                                        env=env, capture_output=True).returncode
                    self.assertEqual(rc == 0, ok)

    def test_the_calls_written_down(self):
        """image/check/setup-calls.sh's (Docker) record: devpi and rock5c
        marked, a console from the image not."""
        devpi = read("image", "check", "setup-calls", "devpi.calls")
        image = read("image", "check", "setup-calls", "image.calls")
        rock5c = read("image", "check", "setup-calls", "rock5c.calls")
        self.assertIn("devmode/install.sh couchmix --setup-sh", devpi)
        self.assertIn("devmode/install.sh couchmix --setup-sh", rock5c)
        self.assertNotIn("--setup-sh", image)
        self.assertIn("devmode/install.sh couchmix ", image)
        self.assertIn("firmware-misc-nonfree gdisk cloud-guest-utils dosfstools", rock5c)
        self.assertNotIn("firmware-misc-nonfree", devpi)
        self.assertNotIn("firmware-misc-nonfree", image)
        for g in ("input", "video", "render", "audio", "netdev"):
            self.assertIn(f"sudo usermod -aG {g} couchmix", rock5c)
        for calls in (devpi, image, rock5c):
            self.assertTrue(calls.rstrip().endswith("exit 0"))
            self.assertNotIn("raspi-config", calls)
            self.assertIn("/etc/systemd/system/getty@tty1.service.d/autologin.conf", calls)
            self.assertIn("60-couchmix-uinput.rules", calls)
            self.assertIn("64-couchmix-aic8800-usb.rules", calls)
            self.assertIn("71-couchmix-pads.rules", calls)
            self.assertIn("/etc/polkit-1/rules.d/50-couchmix-timedate.rules", calls, "the time zone's rule, on all")
            self.assertNotRegex(calls, r"timedatectl|/etc/localtime|time-zone-auto", "no zone set, no marker")

    def test_the_time_zone(self):
        """The console's user may set the time zone
        through timedated (polkit) and nothing else of timedated's; only
        the image marks it never chosen, so setup.sh's console (the dev
        Pi) is never changed by itself."""
        text = read("console", "pi", "steps", "time.sh")
        self.assertEqual(sorted(set(re.findall(r'"(org\.freedesktop\.[\w.-]+)"', text))),
                         ["org.freedesktop.timedate1.set-timezone"])
        self.assertIn('subject.user == "$CM_USER"', text)
        custom = read("image", "customize.sh")
        self.assertIn('> "$CM/time-zone-auto"', custom)
        for f in self.files + ["lib.sh"]:
            self.assertNotIn("time-zone-auto", read("console", "pi", "steps", f), f)
            self.assertNotRegex(read("console", "pi", "steps", f), r"timedatectl\s+set|/etc/localtime", f)
        self.assertNotIn("time-zone-auto", read("console", "pi", "setup.sh"))
        self.assertIn('"time-zone-auto"', read("system", "couchmix_system", "service.py"),
                      "couchmix-system's default marker is the one the image writes")

    def test_rpi_connect_out_of_the_image_only(self):
        """Purged from the Pi image, with what only it
        brought, and nothing else may go with it; the dev Pi's is left."""
        custom = read("image", "customize.sh")
        self.assertIn("apt-get -s purge rpi-connect-lite", custom)
        self.assertIn('if [ "$takes" != rpi-connect-lite ]; then', custom)
        self.assertIn("apt-get purge -y -qq rpi-connect-lite", custom)
        self.assertIn("removed-from-base.txt", custom)
        for f in self.files + ["lib.sh"]:
            self.assertNotIn("rpi-connect", read("console", "pi", "steps", f), f)

    def test_the_reboot_fallback(self):
        """Real on a console from the image; the dev
        Pi keeps the dry run setup.sh's file makes."""
        unit = read("console", "pi", "systemd", "couchmix-reboot@.service")
        self.assertIn("reboot-dry-run", unit)
        self.assertIn("systemctl reboot", unit)
        session = read("console", "pi", "steps", "session.sh")
        self.assertRegex(session, r'if live && ! image_console; then\n\s+touch "\$CM_HOME/\.config/couchmix/'
                                  r'reboot-dry-run"')
        self.assertNotIn("reboot-dry-run", read("image", "customize.sh"))
        for name in ("launcher/systemd/couchmix-launcher.service", "console/pi/systemd/couchmix-supervisor.service"):
            self.assertIn("OnFailure=couchmix-reboot@%n.service", read(*name.split("/")), name)

    def test_the_shim_is_built(self):
        runner = read("console", "pi", "steps", "runner.sh")
        self.assertIn("make -s -C", runner)
        self.assertIn("couchmix-shim.stamp", runner)


class Layout(unittest.TestCase):
    def test_rootfs_verifier_ignores_paths_outside_packaged_trees(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs

        for path in ("", "README.md", "dev/tool.py", "console/"):
            with self.subTest(path=path):
                self.assertFalse(check_rootfs.packaged(path))

    def test_the_image_copies_the_code_as_deploy_does(self):
        deploy = read("console", "pi", "deploy.sh")
        image = read("image", "customize.sh")
        for dest in ("couchmix-console", "couchmix-launcher", "couchmix-system"):
            self.assertEqual(excludes(image, dest), excludes(deploy, dest), dest)
            unified_dest = "$app/" + dest.removeprefix("couchmix-")
            self.assertEqual(excludes(read("image", "mmdebstrap.sh"), unified_dest), excludes(deploy, dest), dest)
        for project in ("launcher", "system"):
            dest = f"couchmix-{project}"
            self.assertEqual(excludes(image, dest), excludes(read(project, "deploy.sh"), dest), dest)

    @unittest.skipUnless(shutil.which("rsync"), "needs rsync")
    def test_rootfs_verifier_matches_the_rsync_rules(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs

        cases = ("runtime.py", "bt/test_bt.py", "bt/Dockerfile.test", "bt/run-tests.sh",
                 "input/test_input.py", "bench/soak.py", "carts/probe/couchmix.json", "runner/tests/test.py",
                 "runner/couchmix-shim.so", "runner/couchmix-wlproxy", "runner/couchmix-audio-fader",
                 "runner/libVkLayer_couchmix_vram.so", "runner/VkLayer_couchmix_vram.json", "nested/__pycache__/compiled.pyc",
                 "tests/test_ui.py", "sim/Dockerfile", "pi/check_display.py", "results/log")
        script = read("image", "customize.sh")
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "src")
            for path in cases:
                target = os.path.join(source, path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                open(target, "a").close()
            for tree in ("console", "launcher", "system"):
                dest = os.path.join(tmp, tree)
                args = ["rsync", "-a"]
                for pattern in excludes(script, f"couchmix-{tree}"):
                    args.extend(["--exclude", pattern])
                subprocess.run([*args, source + "/", dest], check=True)
                for path in cases:
                    self.assertEqual(check_rootfs.packaged(f"{tree}/{path}"),
                                     os.path.isfile(os.path.join(dest, path)), f"{tree}/{path}")

    def test_install_pi_has_an_image_mode(self):
        text = read("launcher", "install-pi.sh")
        self.assertIn("--image) IMAGE=1", text)
        # No sudo but through $SUDO, which --image empties.
        code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        self.assertEqual([l for l in code if re.search(r"(^|\s)sudo\s", l)], [])


class Build(unittest.TestCase):
    def test_only_gits_files_go_in(self):
        """Not the worktree: an untracked or ignored file lying in it (a key,
        a scratch file) would ship under a clean revision's name."""
        text = read("image", "build.sh")
        self.assertIn("git describe --tags --match 'v[0-9]*' --always --dirty --abbrev=12", text)
        self.assertIn("git archive", text)
        self.assertIn("TREE=$(git stash create)", text, "changes not committed too, as -dirty says")
        self.assertNotIn('"$REPO":/repo', text, "the checkout isn't mounted into the build")
        inside = read("image", "inside.sh")
        self.assertNotRegex(inside, r"(^|[\s\"])/repo\b", "nothing read from /repo")

    def test_gpt_and_uboot_protection_in_inside_sh(self):
        """ROCK 5C uses GPT with raw U-Boot sectors at 64..32767: inside.sh
        must relocate backup GPT headers on grow/shrink, leave >=64 trailing
        sectors before truncate, and verify U-Boot sectors are untouched."""
        inside = read("image", "inside.sh")
        self.assertIn('sgdisk -e "$IMG"', inside)
        self.assertIn('sgdisk -v "$IMG"', inside)
        self.assertIn("MIN_FIRST_SECTOR", inside)
        self.assertIn("skip=64 count=$((first_start - 64))", inside)
        self.assertIn("truncate -s $(((root_start + sectors + 64) * 512))", inside)
        dockerfile = read("image", "builder", "Dockerfile")
        self.assertIn("gdisk", dockerfile)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_build_cli_rejects_bad_board_and_unpaired_overrides(self):
        build_sh = os.path.join(REPO, "image", "build.sh")
        for args, msg in (
            (["--board", "rk3588-unknown"], "unknown board"),
            (["--board", "../pi5"], "unknown board"),
            (["--base-url", "https://example.com/os.img.xz"], "must be given together"),
            (["--base-sha256", "0" * 64], "must be given together"),
            (["--base-url", "https://example.com/os.img.xz", "--base-sha256", "not-a-sha"], "invalid sha256"),
        ):
            r = subprocess.run(["bash", build_sh, *args], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, f"{args}: {r.stdout} {r.stderr}")
            self.assertIn(msg, r.stderr)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_archive_leaves_untracked_and_ignored_files_out(self):
        tmp = tempfile.mkdtemp(prefix="image-archive-")
        self.addCleanup(shutil.rmtree, tmp)
        git = ["git", "-C", tmp, "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q", tmp], check=True)
        os.makedirs(os.path.join(tmp, "console"))
        for name, text in (("console/kept.py", "x"), ("console/.gitignore", "*.sav\n")):
            with open(os.path.join(tmp, name), "w") as f:
                f.write(text)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "x"], check=True)
        for name in ("console/stray.key", "console/game.sav"):
            with open(os.path.join(tmp, name), "w") as f:
                f.write("secret")
        with open(os.path.join(tmp, "console/kept.py"), "w") as f:
            f.write("changed")
        tree = subprocess.run(git + ["stash", "create"], capture_output=True, text=True).stdout.strip() or "HEAD"
        names = subprocess.run(git + ["archive", "--format=tar", tree, "console"], capture_output=True).stdout
        listed = subprocess.run(["tar", "-tf", "-"], input=names, capture_output=True).stdout.decode().split()
        self.assertEqual(sorted(listed), ["console/", "console/.gitignore", "console/kept.py"])
        self.assertEqual(subprocess.run(git + ["stash", "list"], capture_output=True, text=True).stdout, "",
                         "the stash isn't touched")


class Pins(unittest.TestCase):
    def test_userspace_candidate_must_match_the_installed_debian_package(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        from check_rootfs import debian_candidate
        policy = """libgbm1:
  Installed: 26.1.6
  Candidate: 26.1.6
  Version table:
 *** 26.1.6 990
        100 http://deb.debian.org/debian trixie-backports/main arm64 Packages
        100 /var/lib/dpkg/status
     25.0.7 500
        500 http://deb.debian.org/debian trixie/main arm64 Packages
"""
        self.assertTrue(debian_candidate(policy, "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy.replace("Candidate: 26", "Candidate: 27"), "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy.replace("deb.debian.org", "apt.armbian.com"), "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy, "libgbm1", "26.1.6", False))

    def test_the_base_images_are_pinned(self):
        build = read("image", "build.sh")
        self.assertIn("BOARD=pi5", build)
        self.assertIn('. "$REPO/image/boards/$BOARD.conf"', build)

        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        boards = check_rootfs.load_boards(REPO)
        self.assertEqual(set(boards), {"pi5", "rock5c", "opi5b", "x86_64"})
        self.assertEqual(boards["x86_64"]["ARCH"], "amd64")
        pi = boards["pi5"]
        self.assertRegex(pi["BASE_SHA256"], r"^[0-9a-f]{64}$")
        self.assertTrue(pi["BASE_URL"].startswith(pi["ALLOWED_URL_PREFIX"]))
        for name in ("rock5c", "opi5b"):
            meta = boards[name]
            self.assertEqual((meta["BOARD"], meta["BOARD_FAMILY"], meta["ARCH"]), (name, "armbian-rk3588", "arm64"))
            self.assertTrue(Path(REPO, "image/boards", name, meta["BSP_LOCK"]).is_file())
            self.assertIn("/releases/download/", meta["BSP_MIRROR"])


def tools(*names):
    return all(shutil.which(n) for n in names)


class CardPartition(unittest.TestCase):
    """The card's files and couchmix-boot.txt go where a computer can write
    them: the Pi's FAT boot partition, and on the ROCK 5C, whose Armbian
    /boot is a directory of its ext4 root partition, a FAT partition the
    image adds (image/card-part.sh), COUCHMIX, mounted at
    /boot/couchmix-card, where developer mode's helper looks too."""

    def boards(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        return check_rootfs, check_rootfs.load_boards(REPO)

    def test_the_board_profiles(self):
        cr, boards = self.boards()
        pi, rock = boards["pi5"], boards["rock5c"]
        self.assertEqual(pi["CARD_MNT"], pi["BOOT_MNT"], "the Pi's boot partition is FAT already")
        self.assertNotIn("CARD_MIB", pi)
        self.assertEqual(rock["CARD_MNT"], "/boot/couchmix-card")
        sys.path.insert(0, os.path.join(REPO, "system"))
        from couchmix_system.devhelper import Paths
        dirs = Paths("/").boot_dirs
        unit = read("system", "devmode", "couchmix-devmode-boot.service")
        for meta in (pi, rock):
            self.assertIn(meta["CARD_MNT"], dirs, "the helper looks there")
            self.assertIn(meta["CARD_MNT"], cr.CARD_DIRS)
            self.assertIn(f"ConditionPathExists=|{meta['CARD_MNT']}/couchmix-dev.pub\n", unit)
        self.assertEqual(set(cr.CARD_DIRS), set(dirs))

    def test_the_build_makes_and_mounts_it(self):
        inside = read("image", "inside.sh")
        self.assertIn('bash "$REPO/image/card-part.sh" "$IMG" "$CARD_MIB"', inside)
        self.assertLess(inside.index("card-part.sh"), inside.index('step "root filesystem grown'),
                        "before the build grows the root filesystem: less to move")
        self.assertIn('mnt "$card" "$MNT$CARD_MNT"', inside)
        self.assertIn('CARD_MNT="$CARD_MNT" CARD_PARTUUID="$CARD_PARTUUID"', inside)
        self.assertIn('fsck.vfat -n "$card"', inside)
        custom = read("image", "customize.sh")
        self.assertIn('CARD_MNT=${CARD_MNT:-$BOOT_MNT}', custom)
        m = re.search(r"printf 'PARTUUID=%s %s vfat %s 0 2\\n' \"\$\{CARD_PARTUUID,,\}\" \"\$CARD_MNT\" \\\n\s+(\S+)", custom)
        self.assertIsNotNone(m, "customize.sh mounts it by its partition GUID")
        opts = m.group(1).split(",")
        for want in ("nofail", "umask=0077",
                     "x-systemd.before=couchmix-firstboot.service",
                     "x-systemd.before=couchmix-devmode-boot.service"):
            self.assertIn(want, opts)
        for script in ("inside-check.sh", "rootfs-tar.sh"):
            self.assertIn("card_part", read("image", "check", script), f"{script} knows the layout")
        self.assertIn("--card-dir", read("image", "test-firstboot.sh"))

    def make_armbian_like(self, img, root_sectors=8192):
        """A GPT image laid out as Armbian's ROCK 5C one: U-Boot's raw sectors
        (here a pattern) at 64.., one Linux partition at 32768, flagged
        LegacyBIOSBootable, and recognisable data in it."""
        size = (32768 + root_sectors + 34) * 512
        with open(img, "wb") as f:
            f.truncate(size)
            f.seek(64 * 512)
            f.write(bytes(range(256)) * ((32768 - 64) * 2))
            f.seek(32768 * 512)
            f.write(os.urandom(root_sectors * 512))
        table = ("label: gpt\nfirst-lba: 34\n"
                 f"start=32768, size={root_sectors}, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, "
                 'name="rootfs", attrs="LegacyBIOSBootable"\n')
        subprocess.run(["sfdisk", "-q", img], input=table, text=True, check=True)
        subprocess.run(["sgdisk", "-e", img], capture_output=True, check=True)

    def table(self, img):
        import json
        out = subprocess.run(["sfdisk", "-J", img], capture_output=True, text=True, check=True).stdout
        return json.loads(out)["partitiontable"]["partitions"]

    @unittest.skipUnless(tools("bash", "sfdisk", "sgdisk", "mkfs.fat"), "needs sfdisk, sgdisk and mkfs.fat")
    def test_card_part_sh(self):
        tmp = tempfile.mkdtemp(prefix="card-part-")
        self.addCleanup(shutil.rmtree, tmp)
        img = os.path.join(tmp, "a.img")
        self.make_armbian_like(img)
        with open(img, "rb") as f:
            f.seek(64 * 512)
            uboot = f.read((32768 - 64) * 512)
            f.seek(32768 * 512)
            data = f.read(8192 * 512)
        (before,) = self.table(img)
        r = subprocess.run(["bash", os.path.join(REPO, "image", "card-part.sh"), img, "32"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        root, card = self.table(img)
        self.assertEqual(root["start"], 32768 + 32 * 2048, "the root filesystem moved past the gap")
        for k in ("size", "type", "uuid", "name", "attrs"):
            self.assertEqual(root.get(k), before.get(k), f"partition 1 keeps its {k}: U-Boot and fstab find it")
        self.assertEqual((card["start"], card["size"], card["name"]), (32768, 32 * 2048, "COUCHMIX"))
        self.assertEqual(card["type"], "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7", "basic data: a computer mounts it")
        with open(img, "rb") as f:
            f.seek(64 * 512)
            self.assertTrue(f.read((32768 - 64) * 512) == uboot, "U-Boot's sectors untouched")
            f.seek(root["start"] * 512)
            self.assertTrue(f.read(8192 * 512) == data, "the root filesystem's data moved with it")
            f.seek(32768 * 512)
            boot = f.read(512)
            # Past FAT headers/root dir: vacated rootfs sectors must be zeroed.
            f.seek((32768 + 1024) * 512)
            tail = f.read(4096 * 512)
        self.assertEqual(boot[510:512], b"\x55\xaa")
        self.assertEqual((boot[43:54], boot[54:62]), (b"COUCHMIX   ", b"FAT16   "))
        self.assertEqual(tail, bytes(len(tail)), "vacated rootfs data inside COUCHMIX is wiped")
        self.assertTrue(r.stdout.count("No problems found"), r.stdout)
        env = dict(os.environ, IMG=img)
        got = subprocess.run(["bash", "-c", f'. "{REPO}/image/loop.sh"; card_part'], env=env,
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(got, "2\n", "loop.sh's card_part finds it, for the checks")
        r = subprocess.run(["bash", os.path.join(REPO, "image", "card-part.sh"), img, "32"],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0, "never twice: it wants the base image's one partition")
        self.assertIn("one partition", r.stderr)
        self.assertEqual(len(self.table(img)), 2)


class ImageMode(unittest.TestCase):
    def test_image_mode_wont_run_on_a_console(self):
        """Not root in a chroot: lib.sh refuses before any step is defined."""
        r = subprocess.run(["bash", "-c", f'CM_MODE=image CM_USER=couchmix; . "{STEPS}/lib.sh"; echo went on'],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("went on", r.stdout)
        self.assertIn("image mode runs as root in the image's chroot", r.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux") or sys.platform == "darwin", "needs bash")
    def test_device_mode_is_the_default(self):
        r = subprocess.run(["bash", "-c", f'. "{STEPS}/lib.sh"; echo "$CM_MODE $CM_USER"; live && echo live'],
                           capture_output=True, text=True, env={**os.environ, "USER": os.environ.get("USER", "x")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ["device", os.environ.get("USER", "x"), "live"])

    def test_customize_wont_run_on_a_console(self):
        text = read("image", "customize.sh")
        self.assertLess(text.index("if ! ischroot; then"), text.index("userconf"))


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class MultiBoard(unittest.TestCase):
    def test_board_detection(self):
        tmp = tempfile.mkdtemp(prefix="board-")
        self.addCleanup(shutil.rmtree, tmp)

        def write_dt(name, compatible):
            d = os.path.join(tmp, name)
            os.mkdir(d)
            with open(os.path.join(d, "compatible"), "wb") as f:
                f.write(b"".join(c.encode() + b"\x00" for c in compatible))
            return os.path.join(d, "compatible")

        def detect(extra_env):
            return subprocess.run(
                ["bash", "-ec", f'. "{STEPS}/lib.sh"; board; board_family'],
                capture_output=True, text=True,
                env={**os.environ, "USER": os.environ.get("USER", "x"), **extra_env},
            )

        for label, compat, expected in (
            ("pi5", "raspberrypi,5-model-b", "pi5 rpi"),
            ("pi500", "raspberrypi,500", "pi5 rpi"),
            ("cm5", "raspberrypi,5-compute-module", "pi5 rpi"),
            ("rock5c", "radxa,rock-5c", "rock5c armbian-rk3588"),
            ("opi5b", "xunlong,orangepi-5b", "opi5b armbian-rk3588"),
        ):
            dt = write_dt(label, [compat])
            found = detect({"CM_DT_COMPATIBLE": dt})
            self.assertEqual(found.returncode, 0, found.stderr)
            self.assertEqual(found.stdout.split(), expected.split(), label)

        vendor = write_dt("vendor-opi", ["rockchip,rk3588s-orangepi-5", "rockchip,rk3588"])
        model = os.path.join(os.path.dirname(vendor), "model")
        with open(model, "wb") as f:
            f.write(b"Orange Pi 5B\0")
        self.assertEqual(detect({"CM_DT_COMPATIBLE": vendor}).stdout.split(), ["opi5b", "armbian-rk3588"])
        with open(model, "wb") as f:
            f.write(b"Orange Pi 5\0")
        self.assertNotEqual(detect({"CM_DT_COMPATIBLE": vendor}).returncode, 0)
        override = detect({"CM_BOARD": "rock5c", "CM_DT_COMPATIBLE": os.path.join(tmp, "pi5", "compatible")})
        self.assertEqual(override.stdout.split(), ["rock5c", "armbian-rk3588"])
        dt = os.path.join(tmp, "unterminated")
        with open(dt, "wb") as f:
            f.write(b"other\0radxa,rock-5c")
        self.assertEqual(detect({"CM_DT_COMPATIBLE": dt}).stdout.split(), ["rock5c", "armbian-rk3588"])
        for path in (os.path.join(tmp, "missing"), write_dt("other", ["rockchip,rk3588"])):
            self.assertNotEqual(detect({"CM_DT_COMPATIBLE": path}).returncode, 0)
        self.assertNotEqual(detect({"CM_BOARD": "unknown"}).returncode, 0)

    def test_check_hardware_gpu_rejects_gpuless_rk3582_and_missing_render_node(self):
        tmp = tempfile.mkdtemp(prefix="gpu-")
        self.addCleanup(shutil.rmtree, tmp)
        dt = os.path.join(tmp, "dt")
        dri = os.path.join(tmp, "dri")
        gpu_dir = os.path.join(dt, "gpu@fb000000")
        os.makedirs(gpu_dir)
        os.makedirs(dri)
        with open(os.path.join(dt, "compatible"), "wb") as f:
            f.write(b"radxa,rock-5c\x00rockchip,rk3588s\x00")

        def run_gpu_check(status_bytes, has_render, need_reboot=0, board="rock5c"):
            with open(os.path.join(gpu_dir, "status"), "wb") as f:
                f.write(status_bytes)
            render = os.path.join(dri, "renderD128")
            if has_render:
                open(render, "w").close()
            elif os.path.exists(render):
                os.remove(render)
            script = (
                f'CM_BOARD={board} CM_DT_ROOT="{dt}" CM_DRI_DIR="{dri}"; '
                f'. "{STEPS}/lib.sh"; . "{STEPS}/devices.sh"; '
                f'need_reboot={need_reboot}; check_hardware_gpu'
            )
            return subprocess.run(
                ["bash", "-c", script],
                capture_output=True, text=True,
                env={**os.environ, "USER": os.environ.get("USER", "x")},
            )

        # ROCK 5C Lite (RK3582) or missing panthor-gpu after reboot: rejected!
        r = run_gpu_check(b"disabled\x00", has_render=False, need_reboot=0)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ROCK 5C Lite / RK3582", r.stderr)

        # First setup.sh run on RK3588 boards before rebooting for overlays=panthor-gpu: warns, exits 0.
        r = run_gpu_check(b"disabled\x00", has_render=False, need_reboot=1, board="rock5c")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARNING", r.stdout)

        # GPU enabled in DT, no reboot pending, but missing /dev/dri/renderD* (e.g. missing firmware): rejected!
        r = run_gpu_check(b"okay\x00", has_render=False, need_reboot=0)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no hardware GPU render node", r.stderr)

        # GPU enabled in DT and /dev/dri/renderD128 present: passes!
        r = run_gpu_check(b"okay\x00", has_render=True, need_reboot=0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("renderD128", r.stdout)

        # Vendor RK3588 DTB with overlays=panthor-gpu: legacy gpu@fb000000 is
        # disabled while gpu-panthor@fb000000 is okay and renderD128 is up.
        panthor_dir = os.path.join(dt, "gpu-panthor@fb000000")
        os.makedirs(panthor_dir)
        with open(os.path.join(panthor_dir, "status"), "wb") as f:
            f.write(b"okay\x00")
        r = run_gpu_check(b"disabled\x00", has_render=True, need_reboot=0)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("renderD128", r.stdout)

    def test_wifi_powersave_discovers_non_wlan0_wireless_interfaces(self):
        tmp = tempfile.mkdtemp(prefix="wifi-")
        self.addCleanup(shutil.rmtree, tmp)
        sys_net = os.path.join(tmp, "net")
        os.makedirs(os.path.join(sys_net, "lo"))
        os.makedirs(os.path.join(sys_net, "eth0"))
        os.makedirs(os.path.join(sys_net, "wlP1p1s0", "wireless"))
        conf = os.path.join(tmp, "50-couchmix-wifi-powersave.conf")
        script = (
            f'CM_SYS_NET="{sys_net}"; '
            f'. "{STEPS}/lib.sh"; '
            'sudo() { echo "SUDO $*"; }; '
            + read("console", "pi", "steps", "network.sh").replace(
                "/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf", conf
            )
            + "\nstep_wifi_powersave\n"
        )
        r = subprocess.run(
            ["bash", "-c", script],
            capture_output=True, text=True,
            env={**os.environ, "USER": os.environ.get("USER", "x")},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SUDO iw dev wlP1p1s0 set power_save off", r.stdout)
        self.assertNotIn("eth0", r.stdout)
        self.assertNotIn(" dev lo ", r.stdout)

    def test_rock5c_customize_and_firstboot_contracts(self):
        custom = read("image", "customize.sh")
        self.assertIn("BOARD=$BOARD\n", custom)
        self.assertIn("BOARD_FAMILY=$BOARD_FAMILY\n", custom)
        self.assertIn("linux-u-boot-.*-vendor", custom)
        self.assertIn("armbian-bsp-cli-.*-vendor", custom)
        self.assertIn("systemctl mask armbian-firstrun.service armbian-ramlog.service", custom)
        self.assertIn("/etc/systemd/system/getty@.service.d/override.conf", custom)
        self.assertIn("/etc/systemd/system/serial-getty@.service.d/override.conf", custom)
        self.assertIn("usermod -p '!' root", custom)
        self.assertIn("/boot/armbianEnv.txt", custom)
        session = read("console", "pi", "steps", "session.sh")
        self.assertIn("/etc/systemd/system/getty@.service.d/override.conf", session)
        firstboot = read("image", "firstboot", "couchmix-firstboot")
        self.assertIn("ssh-keygen -A", firstboot)
        self.assertIn("growpart", firstboot)
        self.assertIn("sgdisk -e", firstboot)
        self.assertIn("resize2fs", firstboot)
        unit = read("image", "firstboot", "couchmix-firstboot.service")
        self.assertIn("Before=couchmix-devmode-boot.service ssh.service\n", unit)


class DeveloperModeByDefault(unittest.TestCase):
    """The image ships developer mode off and clean, and its boot unit
    turns it on at the console's first boot (no state yet): check_rootfs's
    checks of both, over a pretend root filesystem."""

    UNIT = "/etc/systemd/system/couchmix-devmode-boot.service"

    def setUp(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        self.cr = check_rootfs
        self.root = tempfile.mkdtemp(prefix="cm-rootfs-")
        self.addCleanup(shutil.rmtree, self.root)
        self.img = check_rootfs.Image(self.root, os.path.join(self.root, "boot"))
        self.put(self.UNIT, read("system", "devmode", "couchmix-devmode-boot.service"))
        wants = self.img.p("/etc/systemd/system/multi-user.target.wants")
        os.makedirs(wants)
        os.symlink(self.UNIT, os.path.join(wants, "couchmix-devmode-boot.service"))

    def put(self, path, text):
        os.makedirs(os.path.dirname(self.img.p(path)), exist_ok=True)
        with open(self.img.p(path), "w") as f:
            f.write(text)

    def results(self, fn):
        import contextlib
        import io
        del self.cr.results[:]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fn(self.img)
        return self.cr.results, out.getvalue()

    def test_the_repos_unit_passes(self):
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(set(got), {"PASS"}, out)
        self.assertIn("no developer mode state", out)

    def test_a_unit_that_only_takes_a_key_fails(self):
        text = read("system", "devmode", "couchmix-devmode-boot.service")
        self.put(self.UNIT, text.replace("ConditionPathExists=|!/var/lib/couchmix-devmode/state.json\n", ""))
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_a_unit_before_the_host_keys_fails(self):
        text = read("system", "devmode", "couchmix-devmode-boot.service")
        self.put(self.UNIT, re.sub(r"^After=.*$", "After=local-fs.target", text, flags=re.M))
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_shipped_clean(self):
        got, out = self.results(self.cr.check_devmode_off)
        self.assertEqual(set(got), {"PASS"}, out)
        for path in ("/var/lib/couchmix-devmode/state.json", "/etc/sudoers.d/couchmix-dev",
                     "/etc/ssh/sshd_config.d/00-couchmix-dev.conf"):
            with self.subTest(path=path):
                self.put(path, "{}\n")
                got, out = self.results(self.cr.check_devmode_off)
                self.assertIn("FAIL", got, out)
                os.remove(self.img.p(path))

    def test_a_unit_after_networkmanager_fails(self):
        text = read("system", "devmode", "couchmix-devmode-boot.service")
        self.put(self.UNIT, re.sub(r"^Before=.*$", "", text, flags=re.M))
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_the_boot_partitions_marker(self):
        """couchmix-boot.txt, as customize.sh writes it, on either board's
        card partition ($CARD_MNT: the Pi's boot partition, /boot/firmware,
        or the ROCK 5C image's own FAT one, /boot/couchmix-card)."""
        custom = read("image", "customize.sh")
        m = re.search(r'cat > "\$CARD_MNT/couchmix-boot\.txt" <<\'EOF\'\n(.*?)\nEOF\n', custom, re.S)
        self.assertIsNotNone(m, "customize.sh writes it to the board's boot partition")
        text = m.group(1) + "\n"
        self.assertEqual(text.splitlines()[0], "couchmix-boot 1", "the marker, exactly, first")
        self.assertIn("Couchmix console's boot partition", text)
        for f in self.cr.CARD_FILES:
            self.assertIn(f, text)
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(got.count("FAIL"), 1, out)
        self.put("/boot/couchmix-boot.txt", text)
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(set(got), {"PASS"}, out)
        self.put("/boot/couchmix-dev.secret", "0" * 64)
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(got.count("FAIL"), 1, out)
        os.remove(self.img.p("/boot/couchmix-dev.secret"))
        self.put("/boot/couchmix-boot.txt", "couchmix-boot 10\n")
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_the_rock5cs_card_partition_mounted(self):
        """armbian-rk3588: fstab mounts the image's own FAT partition at
        /boot/couchmix-card (check_card_mount), and the marker is checked
        there, not in the ext4 /boot."""
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(got.count("FAIL"), 2, out)
        line = ("PARTUUID=0b6f4c1e-8d2a-4c8e-9a51-3f2b7c9d1e40 /boot/couchmix-card vfat "
                "defaults,nofail,noatime,umask=0077,x-systemd.device-timeout=10s,"
                "x-systemd.before=couchmix-firstboot.service,"
                "x-systemd.before=couchmix-devmode-boot.service 0 2\n")
        self.put("/etc/fstab", "UUID=1234 / ext4 defaults 0 1\n" + line)
        os.makedirs(self.img.p("/boot/couchmix-card"))
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(set(got), {"PASS"}, out)
        # Matching PARTUUID passes, mismatched PARTUUID fails.
        self.img.card_partuuid = "0b6f4c1e-8d2a-4c8e-9a51-3f2b7c9d1e40"
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(set(got), {"PASS"}, out)
        self.img.card_partuuid = "ffffffff-ffff-ffff-ffff-ffffffffffff"
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(got.count("FAIL"), 1, out)
        self.img.card_partuuid = None
        self.put("/etc/fstab", line.replace("umask=0077,", ""))
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(got.count("FAIL"), 1, "root's alone: a pairing secret passes through it")
        card = self.cr.Image(self.root, self.img.p("/boot"), self.img.p("/boot/couchmix-card"))
        self.put("/boot/couchmix-boot.txt", "couchmix-boot 1\n")
        del self.cr.results[:]
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            self.cr.check_boot_marker(card)
        self.assertEqual(self.cr.results.count("FAIL"), 1, "the marker in /boot is no use to a computer")

    def test_nothing_in_the_build_turns_it_on(self):
        """Neither customize.sh nor the steps it runs write the state or
        start the helper: a state in the image would keep developer mode
        off on every console made from it."""
        custom = read("image", "customize.sh")
        image_calls = read("image", "check", "setup-calls", "image.calls")
        for text, name in ((custom, "customize.sh"), (image_calls, "image.calls")):
            self.assertNotIn("state.json", text, name)
            self.assertNotRegex(text, r"couchmix-devmode(@on| on| boot)", name)
        self.assertIn("systemctl disable ssh.service ssh.socket", custom)


class HardeningAndAudioTest(unittest.TestCase):
    def test_audio_capture_dropins_and_libpipewire_runtime_kept(self):
        wp = read("console", "pi", "wireplumber", "50-couchmix-no-capture.conf")
        for needle in ("monitor.alsa.rules", "~alsa_input.*",
                       "monitor.bluez.rules", "~bluez_input.*",
                       "Audio/Source", "node.disabled = true"):
            self.assertIn(needle, wp)

        pw_pulse = read("console", "pi", "pipewire", "50-couchmix-no-record.conf")
        for needle in ("pulse.rules", "quirks = [ block-record-stream ]",
                       '{ pulse.server.type = "~.*" }', '{ pulse.server.type = null }',
                       "pulse.properties", "pulse.allow-module-loading = false"):
            self.assertIn(needle, pw_pulse)
        for line in pw_pulse.splitlines():
            stripped = line.split("#", 1)[0]
            self.assertNotIn("{ }", stripped)

        devices = read("console", "pi", "steps", "devices.sh")
        self.assertIn("step_no_audio_capture() {", devices)
        self.assertIn("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf", devices)
        self.assertIn("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf", devices)

        for calls_name in ("devpi.calls", "image.calls", "rock5c.calls"):
            calls = read("image", "check", "setup-calls", calls_name)
            self.assertIn("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf", calls, calls_name)
            self.assertIn("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf", calls, calls_name)

        # libpipewire-0.3-0t64 must stay in PKGS_RUNTIME (ld.so load-time dep of libsdl3-0/libopenal1).
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        pkgs_text = read("console", "pi", "steps", "packages.sh")
        self.assertIn("libpipewire-0.3-0t64", check_rootfs.shell_array(pkgs_text, "PKGS_RUNTIME"))
        # A ")" in a comment doesn't end the array: the GLFW libraries after it count too.
        runtime = check_rootfs.shell_array(pkgs_text, "PKGS_RUNTIME")
        self.assertIn("libgles1", runtime)
        self.assertIn("libgles1", check_rootfs.shell_array(pkgs_text, "PKGS_CONSOLE"))
        self.assertEqual(check_rootfs.shell_array(pkgs_text, "PKGS_BUILD"), ["make", "gcc", "libc6-dev", "libpipewire-0.3-dev"])
        self.assertEqual(check_rootfs.shell_array("A=(\n  x # (y)\n  z\n)\nB=(w)\n", "A"), ["x", "z"])
        check_src = read("image", "check", "check_rootfs.py")
        self.assertIn("50-couchmix-no-capture.conf", check_src)
        self.assertIn("50-couchmix-no-record.conf", check_src)

    def test_udev_and_systemd_quoting_hardening(self):
        devices = read("console", "pi", "steps", "devices.sh")
        self.assertIn("/bin/chgrp -- input '/sys%p/brightness'", devices)
        self.assertIn("/bin/chmod -- g+w '/sys%p/brightness'", devices)
        switch = read("console", "pi", "udev", "63-couchmix-switch-hidraw.rules")
        self.assertIn('SUBSYSTEMS=="hid", KERNELS=="0005:057E:*|0003:057E:*"', switch)
        self.assertIn('OWNER:="root", GROUP:="input", MODE:="0660"', switch)
        hidraw = read("console", "pi", "udev", "72-couchmix-hidraw.rules")
        self.assertIn('TAG-="uaccess"', hidraw)
        self.assertIn('ENV{COUCHMIX_SWITCH_HIDRAW}!="1", OWNER:="root", GROUP:="root", MODE:="0600"', hidraw)

        pads_rule = read("console", "pi", "udev", "71-couchmix-pads.rules")
        self.assertIn("'$attr{phys}'", pads_rule)
        self.assertNotRegex(pads_rule, r'(?<!\')\$attr\{phys\}')

        pad_node = read("console", "pi", "udev", "couchmix-pad-node")
        self.assertIn("case $major in\n  ''|*[!0-9]*)", pad_node)
        self.assertIn("case $minor in\n  ''|*[!0-9]*)", pad_node)

        reboot = read("console", "pi", "systemd", "couchmix-reboot@.service")
        self.assertIn('_ "%i" "%h"', reboot)
        self.assertNotIn("'%i'", reboot)
        # Verify the sh -c snippet treats $1 as data even if it contains quotes/command substitutions.
        m = re.search(r"ExecStart=/bin/sh -c '(.*)' _ \"%i\" \"%h\"$", reboot.replace("\\\n", "\n"), re.S)
        self.assertIsNotNone(m, reboot)
        tmp = tempfile.mkdtemp(prefix="reboot-")
        self.addCleanup(shutil.rmtree, tmp)
        os.makedirs(os.path.join(tmp, ".config", "couchmix"))
        open(os.path.join(tmp, ".config", "couchmix", "reboot-dry-run"), "w").close()
        pwned = os.path.join(tmp, "pwned")
        evil_instance = f"unit'; touch {pwned}; $(touch {pwned})"
        r = subprocess.run(
            ["/bin/sh", "-c", m.group(1), "_", evil_instance, tmp],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(pwned), "metacharacters in %i must not execute")
        with open(os.path.join(tmp, "couchmix", "results", "reboot.log")) as f:
            self.assertIn(evil_instance, f.read())

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_deploy_and_claim_validate_host_arguments(self):
        for rel in (("console", "pi", "deploy.sh"), ("console", "pi", "claim.sh")):
            text = read(*rel)
            self.assertIn("-*)", text, "/".join(rel))
            for line in text.replace("\\\n", " ").splitlines():
                stripped = line.lstrip()
                if stripped.startswith("ssh ") or stripped.startswith("rsync "):
                    self.assertIn(" -- ", f" {stripped} ", f"{'/'.join(rel)}: {stripped}")
            r = subprocess.run(
                ["bash", os.path.join(REPO, *rel), "-oProxyCommand=evil"],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 2, f"{rel}: {r.stdout} {r.stderr}")



class RootfsChecksTest(unittest.TestCase):
    def setUp(self):
        check_dir = os.path.join(REPO, "image", "check")
        if check_dir not in sys.path:
            sys.path.insert(0, check_dir)
        import check_rootfs
        self.cr = check_rootfs
        self.cr.results.clear()
        self.addCleanup(self.cr.results.clear)
        self.tmp = tempfile.mkdtemp(prefix="cm-rootfs-checks-")
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_platform_contract_installed_for_the_selected_board(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        img = self.cr.Image(self.tmp, self.tmp)
        files = self.cr.platform_files("pi5")
        for dest, src, mode in files:
            path = Path(img.p(dest))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(Path(REPO, src).read_bytes())
            path.chmod(mode)
        profile = Path(img.p("/etc/couchmix/device.json"))
        real_lstat = Path.lstat

        def root_stat(path):
            st = real_lstat(path)
            return SimpleNamespace(st_mode=st.st_mode, st_uid=0, st_gid=0, st_size=st.st_size)

        with patch.object(Path, "lstat", root_stat), patch.object(self.cr, "check") as check:
            self.cr.check_root_files(img, REPO, files)
            self.assertEqual(check.call_count, len(files))
            self.assertTrue(all(call.args[1] for call in check.call_args_list))

            def assert_rejected():
                check.reset_mock()
                self.cr.check_root_files(img, REPO, files)
                failed = [call.args[0] for call in check.call_args_list if not call.args[1]]
                self.assertEqual(len(failed), 1)
                self.assertIn("/etc/couchmix/device.json", failed[0])

            profile.write_bytes(Path(REPO, "image/boards/rock5c/device.json").read_bytes())
            assert_rejected()
            profile.unlink()
            profile.symlink_to(Path(REPO, "image/boards/pi5/device.json"))
            assert_rejected()
            profile.unlink()
            assert_rejected()

    def _run_check_packages(self, extra_pkgs=(), build_only=None, family="rpi"):
        import contextlib
        import io

        case_dir = tempfile.mkdtemp(dir=self.tmp)
        root = os.path.join(case_dir, "root")
        boot = os.path.join(root, "boot")
        os.makedirs(os.path.join(root, "var", "lib", "dpkg"), exist_ok=True)
        os.makedirs(boot, exist_ok=True)

        steps = read("console", "pi", "steps", "packages.sh")
        pkgs = list(self.cr.shell_array(steps, "PKGS_CONSOLE"))
        if family == "armbian-rk3588":
            pkgs += self.cr.shell_array(steps, "PKGS_ARMBIAN_RK3588")
        pkgs += [l.strip() for l in read("launcher", "packages.txt").splitlines()
                 if l.strip() and not l.startswith("#")]
        pkgs += ["openssh-server", "sudo", "iw", "avahi-daemon", "polkitd", "tzdata", "wireless-regdb"]
        pkgs += list(extra_pkgs)

        status_path = os.path.join(root, "var", "lib", "dpkg", "status")
        with open(status_path, "w") as f:
            for p in dict.fromkeys(pkgs):
                f.write(f"Package: {p}\nStatus: install ok installed\nVersion: 1.0\n\n")

        records = os.path.join(case_dir, "records")
        os.makedirs(records, exist_ok=True)
        if build_only is not None:
            with open(os.path.join(records, "build-only-packages.txt"), "w") as f:
                if build_only:
                    f.write("\n".join(build_only) + "\n")

        img = self.cr.Image(root, boot)
        self.cr.results.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.cr.check_packages(img, REPO, records, family)
        return list(self.cr.results), out.getvalue()

    def test_game_network_checks_builtins_and_shipped_modules_per_kernel(self):
        from contextlib import redirect_stdout
        from io import StringIO
        root = Path(self.tmp)
        conf = root / "etc/modules-load.d/couchmix-network.conf"
        conf.parent.mkdir(parents=True)
        required = "tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit".split()
        conf.write_text("\n".join(required))
        (root / "boot").mkdir()
        for version in ("board-a", "board-b"):
            tree = root / "usr/lib/modules" / version / "kernel"
            tree.mkdir(parents=True)
            (root / "boot" / f"config-{version}").write_text("CONFIG_NF_TABLES_INET=y\nCONFIG_NF_CONNTRACK_MARK=y\n")
            (tree.parent / "modules.builtin").write_text("kernel/drivers/net/tun.ko\n")
            for name in required[1:]:
                (tree / f"{name}.ko.xz").touch()
        img = self.cr.Image(self.tmp, self.tmp)
        with redirect_stdout(StringIO()):
            self.cr.check_game_network(img)
        self.assertNotIn("FAIL", self.cr.results)
        # One bootable kernel missing the cap must fail even if its sibling ships it.
        (tree / "nft_connlimit.ko.xz").unlink()
        with redirect_stdout(StringIO()):
            self.cr.check_game_network(img)
        self.assertEqual(self.cr.results.count("FAIL"), 1)

    def test_rpi_base_toolchain_allows_empty_build_only_record(self):
        got, out = self._run_check_packages(
            extra_pkgs=("linux-headers-rpi-2712", "libc6-dev"),
            build_only=[],
        )
        self.assertEqual(got.count("FAIL"), 0, out)

    def test_rpi_without_base_toolchain_fails_with_libc6_dev_present(self):
        got, out = self._run_check_packages(
            extra_pkgs=("libc6-dev",),
            build_only=[],
        )
        self.assertIn("FAIL the build's packages gone, but libraries the image uses", out)
        self.assertIn("FAIL no libc6-dev", out)
        self.assertEqual(got.count("FAIL"), 2, out)

    def test_missing_build_only_record_fails_even_with_linux_headers(self):
        got, out = self._run_check_packages(
            extra_pkgs=("linux-headers-rpi-2712", "libc6-dev"),
            build_only=None,
        )
        self.assertIn("FAIL the build's packages gone, but libraries the image uses: no record", out)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_dev_package_in_build_only_still_present_fails_even_with_linux_headers(self):
        got, out = self._run_check_packages(
            extra_pkgs=("linux-headers-rpi-2712", "libc6-dev"),
            build_only=["libc6-dev"],
        )
        self.assertIn("FAIL the build's packages gone, but libraries the image uses", out)
        self.assertIn("FAIL no libc6-dev", out)
        self.assertEqual(got.count("FAIL"), 2, out)

    def test_non_empty_build_only_with_runtime_lib_kept_passes(self):
        got, out = self._run_check_packages(
            extra_pkgs=("libfoo0",),
            build_only=["make", "gcc", "libc6-dev", "libfoo0"],
        )
        self.assertEqual(got.count("FAIL"), 0, out)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_check_rootfs_revision_extraction(self):
        script = read("image", "check-rootfs.sh")
        m = re.search(r"^rev=\n.*?^fi$", script, re.M | re.S)
        self.assertIsNotNone(m, "revision extraction block in image/check-rootfs.sh")
        block = m.group(0)

        cases = [
            ("couchmix-launcher-pi5-20261204-2e4fff53fd09", "2e4fff53fd09", True),
            ("couchmix-launcher-pi5-20261204-v0.1.0-13-g2e4fff53fd09", "v0.1.0-13-g2e4fff53fd09", True),
            ("couchmix-launcher-rock5c-20261204-v0.2.0", "v0.2.0", True),
            ("couchmix-launcher-rock5c-20261204-v0.2.0-rc.1", "v0.2.0-rc.1", True),
            ("couchmix-launcher-unknown-20261204-v0.2.0", "", False),
            ("couchmix-launcher-pi5-20261204-v0.2.0-dirty", "v0.2.0-dirty", False),
        ]
        for name, expected_rev, expect_git_files in cases:
            with self.subTest(name=name):
                out_dir = tempfile.mkdtemp(dir=self.tmp)
                bash_src = (
                    f'REPO="{REPO}"\n'
                    f'DIR="{out_dir}"\n'
                    f'NAME="{name}"\n'
                    'git() {\n'
                    '  case "$1" in\n'
                    '    cat-file) return 0 ;;\n'
                    '    ls-tree) printf "%s\\n" "$4" ;;\n'
                    '  esac\n'
                    '}\n'
                    + block
                    + '\nprintf "REV=%s\\n" "$rev"\n'
                )
                r = subprocess.run(["bash", "-c", bash_src], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"REV={expected_rev}\n", r.stdout)
                git_files = os.path.join(out_dir, f"{name}.git-files.txt")
                if expect_git_files:
                    self.assertTrue(os.path.isfile(git_files), r.stdout)
                    with open(git_files) as f:
                        self.assertEqual(f.read().strip(), expected_rev)
                    self.assertNotIn("isn't a commit here", r.stdout)
                else:
                    self.assertFalse(os.path.exists(git_files), r.stdout)
                    self.assertIn("isn't a commit here", r.stdout)


if __name__ == "__main__":
    unittest.main()
