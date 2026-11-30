#!/usr/bin/env python3
"""The image pipeline's scripts, read rather than run: no Docker needed.

  python3 -m unittest discover -s image/tests        (from the repo root)

setup.sh and image/customize.sh share console/pi/steps; these check they
still agree (every step, in the same order, the development console's own
left out of the image), that the image lays the code out as deploy.sh does,
that every board profile is pinned with SHA-256, that GPT /
Rockchip U-Boot sectors are protected, that image mode won't run on a
console, and that the image ships developer mode off for its boot unit to
turn on at the first boot. The image itself is checked by image/check-rootfs.sh and
image/test-firstboot.sh.
"""

import os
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
        self.all = [s for f in self.files for s in defined(f)]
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
        """setup.sh there: the bench's packages, rules and venv, and the
        reboot fallback's dry run, are developer mode's extras, which off
        takes away."""
        for f, why in (("packages.sh", "bench=()"), ("dev.sh", "if image_console; then"),
                       ("session.sh", "if live && ! image_console; then")):
            self.assertIn(why, read("console", "pi", "steps", f), f)

    def test_setup_waits_for_developer_modes_extras(self):
        text = read("console", "pi", "steps", "packages.sh")
        body = text[text.index("step_packages() {"):]
        self.assertLess(body.index("wait_for_devmode_extras"), body.index("apt-get"))
        self.assertIn("systemctl is-active couchmix-devmode@extras.service", text)
        self.assertEqual(len(re.findall(r'apt-get "\$\{APT_LOCK\[@\]\}"', body)), 2)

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
        self.assertIn("firmware-misc-nonfree gdisk cloud-guest-utils", rock5c)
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
    def test_the_image_copies_the_code_as_deploy_does(self):
        deploy = read("console", "pi", "deploy.sh")
        image = read("image", "customize.sh")
        for dest in ("couchmix-console", "couchmix-launcher", "couchmix-system"):
            self.assertEqual(excludes(image, dest), excludes(deploy, dest), dest)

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
        tmp = tempfile.mkdtemp(prefix="m20-archive-")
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


class ImagerGuard(unittest.TestCase):
    """image/firstboot/couchmix-no-firstrun: Imager 1's firstrun.sh, taken
    off cmdline.txt and deleted unrun, then a boot again."""
    LINE = ("console=serial0,115200 console=tty1 root=PARTUUID=4e639091-02 rootfstype=ext4 fsck.repair=yes rootwait "
            "quiet cgroup_enable=memory video=HDMI-A-1:1920x1080@60")
    IMAGER = " systemd.run=/boot/firmware/firstrun.sh systemd.run_success_action=reboot " \
             "systemd.unit=kernel-command-line.target"

    def run_it(self, line, firstrun=True):
        tmp = tempfile.mkdtemp(prefix="m20-nofr-")
        self.addCleanup(shutil.rmtree, tmp)
        with open(os.path.join(tmp, "cmdline.txt"), "w") as f:
            f.write(line + "\n")
        if firstrun:
            with open(os.path.join(tmp, "firstrun.sh"), "w") as f:
                f.write("#!/bin/bash\n/usr/lib/userconf-pi/userconf 'me' '$y$hash'\n")
        env = {"PATH": os.environ["PATH"], "CMDLINE": os.path.join(tmp, "cmdline.txt"), "BOOT": tmp,
               "LOG": os.path.join(tmp, "log"), "REBOOT": "echo REBOOTING"}
        r = subprocess.run(["bash", os.path.join(REPO, "image", "firstboot", "couchmix-no-firstrun")],
                           capture_output=True, text=True, env=env)
        with open(os.path.join(tmp, "cmdline.txt")) as f:
            return r, f.read(), sorted(os.listdir(tmp))

    def test_imagers_customisation_is_taken_away(self):
        r, cmdline, files = self.run_it(self.LINE + self.IMAGER)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(cmdline, self.LINE + "\n", "the console's own line, nothing else changed")
        self.assertEqual(files, ["cmdline.txt", "log"], "firstrun.sh deleted, unrun")
        self.assertIn("REBOOTING", r.stdout)

    def test_a_line_without_it_is_left_alone(self):
        r, cmdline, files = self.run_it(self.LINE, firstrun=False)
        self.assertEqual((r.returncode, cmdline), (0, self.LINE + "\n"))
        self.assertNotIn("REBOOTING", r.stdout)

    def test_the_unit_runs_first_and_only_then(self):
        unit = read("image", "firstboot", "couchmix-no-firstrun.service")
        for want in ("ConditionKernelCommandLine=systemd.run\n", "Before=sysinit.target kernel-command-line.service",
                     "DefaultDependencies=no\n", "RequiresMountsFor=/boot/firmware\n", "WantedBy=sysinit.target\n"):
            self.assertIn(want, unit)
        self.assertIn("systemctl enable couchmix-no-firstrun.service", read("image", "customize.sh"))


class Pins(unittest.TestCase):
    EXPECTED_RPI = ("pi4", "pi5")
    EXPECTED_RK3588 = (
        "orangepi5", "orangepi5b", "orangepi5max", "orangepi5plus", "orangepi5pro", "orangepi5ultra",
        "rock5a", "rock5b", "rock5bplus", "rock5c",
    )

    def test_the_base_images_are_pinned(self):
        build = read("image", "build.sh")
        self.assertIn("BOARD=pi5", build)
        self.assertIn('. "$REPO/image/boards/$BOARD.conf"', build)

        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        boards = check_rootfs.load_boards(REPO)
        self.assertEqual(sorted(boards), sorted(self.EXPECTED_RPI + self.EXPECTED_RK3588))

        for name in self.EXPECTED_RPI:
            meta = boards[name]
            self.assertEqual(meta.get("BOARD"), name)
            self.assertEqual(meta.get("BOARD_FAMILY"), "rpi")
            self.assertTrue(meta["BASE_URL"].startswith(meta["ALLOWED_URL_PREFIX"]), name)
            self.assertTrue(meta["BASE_URL"].startswith("https://downloads.raspberrypi.com/raspios_lite_arm64/images/"), name)
            self.assertRegex(meta["BASE_URL"], r"/\d{4}-\d{2}-\d{2}-raspios-trixie-arm64-lite\.img\.xz$")
            self.assertRegex(meta["BASE_SHA256"], r"^[0-9a-f]{64}$")
            self.assertEqual(meta.get("BOOT_MNT"), "/boot/firmware")
            self.assertEqual(meta.get("MIN_FIRST_SECTOR"), "2048")

        for name in self.EXPECTED_RK3588:
            meta = boards[name]
            self.assertEqual(meta.get("BOARD"), name)
            self.assertEqual(meta.get("BOARD_FAMILY"), "armbian-rk3588")
            self.assertTrue(meta["BASE_URL"].startswith(meta["ALLOWED_URL_PREFIX"]), name)
            self.assertTrue(
                meta["BASE_URL"].startswith("https://dl.armbian.com/")
                or meta["BASE_URL"].startswith("https://github.com/armbian/community/releases/download/"),
                meta["BASE_URL"],
            )
            self.assertRegex(meta["BASE_URL"], r"_trixie_vendor_[\d.]+_minimal\.img\.xz$")
            self.assertRegex(meta["BASE_SHA256"], r"^[0-9a-f]{64}$")
            self.assertEqual(meta.get("BOOT_MNT"), "/boot")
            self.assertEqual(meta.get("MIN_FIRST_SECTOR"), "32768")
            if name == "rock5c":
                self.assertEqual(meta.get("HAS_AIC8800"), "1")
            else:
                self.assertNotEqual(meta.get("HAS_AIC8800"), "1")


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
        tmp = tempfile.mkdtemp(prefix="m-board-")
        self.addCleanup(shutil.rmtree, tmp)

        def write_dt(name, compatible, model=None):
            d = os.path.join(tmp, name)
            os.mkdir(d)
            with open(os.path.join(d, "compatible"), "wb") as f:
                f.write(b"".join(c.encode() + b"\x00" for c in compatible))
            if model:
                with open(os.path.join(d, "model"), "wb") as f:
                    f.write(model.encode() + b"\x00")
            return os.path.join(d, "compatible")

        def detect(extra_env):
            r = subprocess.run(
                ["bash", "-c", f'. "{STEPS}/lib.sh"; printf "%s %s\\n" "$(board)" "$(board_family)"'],
                capture_output=True, text=True,
                env={**os.environ, "USER": os.environ.get("USER", "x"), **extra_env},
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            return tuple(r.stdout.strip().split())

        rk = "armbian-rk3588"
        # The compatibles are the kernels' own: Raspberry Pi OS's, Armbian's
        # vendor 6.1 kernel's (rk-6.1-rkr5.1, where the Orange Pis are
        # "rockchip,...-orangepi-5..." and the 5B has the 5's), and mainline's.
        cases = (
            ("pi5", ["raspberrypi,5-model-b", "brcm,bcm2712"], None, ("pi5", "rpi")),
            ("pi500", ["raspberrypi,500", "brcm,bcm2712"], None, ("pi5", "rpi")),
            ("cm5", ["raspberrypi,5-compute-module", "brcm,bcm2712"], None, ("pi5", "rpi")),
            ("pi4", ["raspberrypi,4-model-b", "brcm,bcm2711"], None, ("pi4", "rpi")),
            ("pi400", ["raspberrypi,400", "brcm,bcm2711"], None, ("pi4", "rpi")),
            ("cm4", ["raspberrypi,4-compute-module", "brcm,bcm2711"], None, ("pi4", "rpi")),
            ("rock5a", ["radxa,rock-5a", "rockchip,rk3588"], None, ("rock5a", rk)),
            ("rock5b", ["radxa,rock-5b", "rockchip,rk3588"], None, ("rock5b", rk)),
            ("rock5bplus", ["radxa,rock-5b-plus", "rockchip,rk3588"], None, ("rock5bplus", rk)),
            ("rock5c", ["radxa,rock-5c", "rockchip,rk3588"], None, ("rock5c", rk)),
            ("opi5", ["rockchip,rk3588s-orangepi-5", "rockchip,rk3588"], "Orange Pi 5", ("orangepi5", rk)),
            ("opi5b", ["rockchip,rk3588s-orangepi-5", "rockchip,rk3588"], "Orange Pi 5B", ("orangepi5b", rk)),
            ("opi5plus", ["rockchip,rk3588-orangepi-5-plus", "rockchip,rk3588"], "Orange Pi 5 Plus",
             ("orangepi5plus", rk)),
            ("opi5pro", ["rockchip,rk3588s-orangepi-5-pro", "rockchip,rk3588"], "Orange Pi 5 Pro",
             ("orangepi5pro", rk)),
            ("opi5max", ["rockchip,rk3588-orangepi-5-max", "rockchip,rk3588"], "Orange Pi 5 Max",
             ("orangepi5max", rk)),
            ("opi5ultra", ["rockchip,rk3588-orangepi-5-ultra", "rockchip,rk3588"], "Orange Pi 5 Ultra",
             ("orangepi5ultra", rk)),
            ("opi5-mainline", ["xunlong,orangepi-5", "rockchip,rk3588s"], "Xunlong Orange Pi 5", ("orangepi5", rk)),
            ("opi5b-mainline", ["xunlong,orangepi-5b", "rockchip,rk3588s"], None, ("orangepi5b", rk)),
            ("opi5plus-mainline", ["xunlong,orangepi-5-plus", "rockchip,rk3588"], None, ("orangepi5plus", rk)),
            ("other-rk3588", ["vendor,custom-board", "rockchip,rk3588"], None, ("rock5c", rk)),
        )
        for label, compatible, model, expected in cases:
            dt = write_dt(label, compatible, model)
            self.assertEqual(detect({"CM_DT_COMPATIBLE": dt}), expected, label)

        pi_dt = os.path.join(tmp, "pi5", "compatible")
        self.assertEqual(detect({"CM_BOARD": "rock5c", "CM_DT_COMPATIBLE": pi_dt}), ("rock5c", rk))
        self.assertEqual(detect({"CM_BOARD": "orangepi5plus", "CM_DT_COMPATIBLE": pi_dt}), ("orangepi5plus", rk))
        self.assertEqual(detect({"CM_BOARD": "pi4", "CM_DT_COMPATIBLE": pi_dt}), ("pi4", "rpi"))
        self.assertEqual(detect({"CM_BOARD": "pi4", "CM_BOARD_FAMILY": rk, "CM_DT_COMPATIBLE": pi_dt}), ("pi4", rk))
        self.assertEqual(detect({"CM_DT_COMPATIBLE": os.path.join(tmp, "missing")}), ("pi5", "rpi"))

    def test_check_hardware_gpu_rejects_gpuless_rk3582_and_missing_render_node(self):
        tmp = tempfile.mkdtemp(prefix="m-gpu-")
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
        for rk_board in ("rock5c", "orangepi5", "orangepi5plus", "rock5b"):
            r = run_gpu_check(b"disabled\x00", has_render=False, need_reboot=1, board=rk_board)
            self.assertEqual(r.returncode, 0, f"{rk_board}: {r.stderr}")
            self.assertIn("WARNING", r.stdout, rk_board)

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
        tmp = tempfile.mkdtemp(prefix="m-wifi-")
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
        for needle in ("pulse.rules", "quirks = [ block-record-stream ]"):
            self.assertIn(needle, pw_pulse)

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
        self.assertIn(
            ("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf", "both"),
            check_rootfs.COUCHMIX_FILES,
        )
        self.assertIn(
            ("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf", "both"),
            check_rootfs.COUCHMIX_FILES,
        )
        check_src = read("image", "check", "check_rootfs.py")
        self.assertIn("50-couchmix-no-capture.conf", check_src)
        self.assertIn("50-couchmix-no-record.conf", check_src)

    def test_udev_and_systemd_quoting_hardening(self):
        devices = read("console", "pi", "steps", "devices.sh")
        self.assertIn("/bin/chgrp -- input '/sys%p/brightness'", devices)
        self.assertIn("/bin/chmod -- g+w '/sys%p/brightness'", devices)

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
        tmp = tempfile.mkdtemp(prefix="m-reboot-")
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
    def test_ssh_and_rsync_host_hardening_in_deploy_claim_and_check_rootfs(self):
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

        check_sh = read("image", "check-rootfs.sh")
        self.assertIn("case $2 in ''|-*) echo \"$usage\" >&2; exit 2 ;; esac", check_sh)
        self.assertIn('ssh -o BatchMode=yes -o ConnectTimeout=15 -- "$DEVPI"', check_sh)
        tmp_img = tempfile.NamedTemporaryFile(prefix="m-fakeimg-", suffix=".img.xz", delete=False)
        tmp_img.close()
        self.addCleanup(os.unlink, tmp_img.name)
        for bad_devpi in (["--devpi", "-oProxyCommand=evil"], ["--devpi", ""], ["--devpi"]):
            r = subprocess.run(
                ["bash", os.path.join(REPO, "image", "check-rootfs.sh"), *bad_devpi, tmp_img.name],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 2, f"{bad_devpi}: {r.stdout} {r.stderr}")
            self.assertIn("usage: image/check-rootfs.sh", r.stderr)


if __name__ == "__main__":
    unittest.main()
