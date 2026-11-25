#!/usr/bin/env python3
"""The image pipeline's scripts, read rather than run: no Docker needed.

  python3 -m unittest discover -s image/tests        (from the repo root)

setup.sh and image/customize.sh share console/pi/steps; these check they
still agree (every step, in the same order, the development console's own
left out of the image), that the image lays the code out as deploy.sh does,
that both pi5 and rock5c board profiles are pinned with SHA-256, that GPT /
Rockchip U-Boot sectors are protected, and that image mode won't run on a
console. The image itself is checked by image/check-rootfs.sh and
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
        """Decided 2026-10-08: the console's user may set the time zone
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
        """Decided 2026-10-08: purged from the Pi image, with what only it
        brought, and nothing else may go with it; the dev Pi's is left."""
        custom = read("image", "customize.sh")
        self.assertIn("apt-get -s purge rpi-connect-lite", custom)
        self.assertIn('if [ "$takes" != rpi-connect-lite ]; then', custom)
        self.assertIn("apt-get purge -y -qq rpi-connect-lite", custom)
        self.assertIn("removed-from-base.txt", custom)
        for f in self.files + ["lib.sh"]:
            self.assertNotIn("rpi-connect", read("console", "pi", "steps", f), f)

    def test_the_reboot_fallback(self):
        """Decided 2026-10-08: real on a console from the image; the dev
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

    def test_no_wasmcart_runner(self):
        """Milestone 021: the runner is the repo's own (console/runner); no
        wasmcart pin, no libnode, no wasmcart build in the image."""
        for path in (("console", "pi", "setup.sh"), ("image", "customize.sh")):
            text = read(*path)
            for word in ("WASMCART", "LIBNODE", "wasmcart-native", "libnode"):
                self.assertNotIn(word, text, "/".join(path))

    def test_the_shim_and_builtin_runtimes_are_built_pinned_and_checked(self):
        runner = read("console", "pi", "steps", "runner.sh")
        self.assertIn("make -s -C", runner)
        self.assertIn("REQUIRE_FULL=1", runner)
        self.assertIn("couchmix-shim.stamp", runner)
        self.assertIn("couchmix-runtimes.stamp", runner)
        self.assertIn("couchmix-tic80.stamp", runner)
        self.assertRegex(runner, r'tic_commit="[0-9a-f]{40}"', "TIC-80 must be pinned to a full commit SHA")
        self.assertIn("-DPREFER_SYSTEM_SDL2=ON", runner)
        self.assertIn("-Wl,-z,max-page-size=16384", runner)
        self.assertIn("/usr/lib/couchmix/runtimes/bin/tic80", runner)
        custom = read("image", "customize.sh")
        self.assertIn("RUNTIME=couchmix-1", custom, "recorded in /etc/couchmix-release")
        self.assertIn("bin/tic80", custom)
        self.assertIn("libWPEWebKit-2", custom)
        check_src = read("image", "check", "check_rootfs.py")
        self.assertIn("bin/tic80", check_src)
        self.assertIn("libWPEWebKit-2", check_src)
        sim_df = read("console", "sim", "Dockerfile")
        self.assertIn("REQUIRE_FULL=1", sim_df)
        self.assertIn("b3dbd597eecfe6742f64001c2fe5ba6c1afe55d9", sim_df)
        self.assertIn("/usr/lib/couchmix/runtimes/bin/tic80", sim_df)
        packages = read("console", "pi", "steps", "packages.sh")
        for pkg in ("bubblewrap", "python3-seccomp", "libsdl2-2.0-0", "libsdl3-0", "cmake", "g++"):
            self.assertIn(pkg, packages)

    def test_adapter_inventory_and_cached_install_upgrade(self):
        src = os.path.join(REPO, "console/runner/runtimes")
        adapters = read(src, "adapters.list").splitlines()
        with mock.patch.object(sys, "path", [os.path.join(REPO, "console"), *sys.path]):
            from runner.manifest import RUNTIME_ADAPTERS
        self.assertCountEqual(adapters, {rt["binary"] for rt in RUNTIME_ADAPTERS.values()})

        with tempfile.TemporaryDirectory() as dst:
            for binary in adapters + ["couchmix-chiaki", "couchmix-cloud", "other-engine"]:
                path = os.path.join(dst, binary)
                open(path, "wb").close()
                os.chmod(path, 0o755)
            subprocess.run(["bash", "-euc", """
                . "$1/runner.sh"
                live() { return 1; }
                runner_adapters_stamp "$2" > "$3/stamp"
                runner_install_adapters "$2" "$3" "$3/stamp"
                runner_install_adapters "$2" "$3" "$3/stamp"
            """, "bash", STEPS, src, dst], check=True, capture_output=True)
            self.assertCountEqual(os.listdir(dst), adapters + ["other-engine", "stamp"])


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
        self.assertIn("cloud-guest-utils", dockerfile)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_build_cli_rejects_bad_board_and_unpaired_overrides(self):
        build_sh = os.path.join(REPO, "image", "build.sh")
        for args, msg in (
            (["--board", "rk3588-unknown"], "unknown board"),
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
    def test_the_base_images_are_pinned(self):
        build = read("image", "build.sh")
        self.assertIn("BOARD=pi5", build)
        self.assertIn('. "$REPO/image/boards/$BOARD.conf"', build)

        pi5 = read("image", "boards", "pi5.conf")
        pi_url = re.search(r"^BASE_URL=(\S+)$", pi5, re.M).group(1)
        pi_sha = re.search(r"^BASE_SHA256=(\S+)$", pi5, re.M).group(1)
        self.assertTrue(pi_url.startswith("https://downloads.raspberrypi.com/raspios_lite_arm64/images/"), pi_url)
        self.assertRegex(pi_url, r"/\d{4}-\d{2}-\d{2}-raspios-trixie-arm64-lite\.img\.xz$")
        self.assertRegex(pi_sha, r"^[0-9a-f]{64}$")
        self.assertIn("BOOT_MNT=/boot/firmware\n", pi5)

        rock5c = read("image", "boards", "rock5c.conf")
        rk_url = re.search(r"^BASE_URL=(\S+)$", rock5c, re.M).group(1)
        rk_sha = re.search(r"^BASE_SHA256=(\S+)$", rock5c, re.M).group(1)
        self.assertTrue(rk_url.startswith("https://dl.armbian.com/rock-5c/"), rk_url)
        self.assertRegex(rk_url, r"_Rock-5c_trixie_vendor_[\d.]+_minimal\.img\.xz$")
        self.assertRegex(rk_sha, r"^[0-9a-f]{64}$")
        self.assertIn("BOOT_MNT=/boot\n", rock5c)
        self.assertIn("MIN_FIRST_SECTOR=32768\n", rock5c)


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
        rk_dt = os.path.join(tmp, "rk-compat")
        pi_dt = os.path.join(tmp, "pi-compat")
        with open(rk_dt, "wb") as f:
            f.write(b"radxa,rock-5c\x00rockchip,rk3588s\x00")
        with open(pi_dt, "wb") as f:
            f.write(b"raspberrypi,5-model-b\x00brcm,bcm2712\x00")

        def detect(extra_env):
            r = subprocess.run(
                ["bash", "-c", f'. "{STEPS}/lib.sh"; board'],
                capture_output=True, text=True,
                env={**os.environ, "USER": os.environ.get("USER", "x"), **extra_env},
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()

        self.assertEqual(detect({"CM_BOARD": "rock5c", "CM_DT_COMPATIBLE": pi_dt}), "rock5c")
        self.assertEqual(detect({"CM_DT_COMPATIBLE": rk_dt}), "rock5c")
        self.assertEqual(detect({"CM_DT_COMPATIBLE": pi_dt}), "pi5")
        self.assertEqual(detect({"CM_DT_COMPATIBLE": os.path.join(tmp, "missing")}), "pi5")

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

        # First setup.sh run on ROCK 5C before rebooting for overlays=panthor-gpu: warns, exits 0.
        r = run_gpu_check(b"disabled\x00", has_render=False, need_reboot=1)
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


from unittest import mock


class MoonlightAndRockchipPackaging(unittest.TestCase):
    """Milestone 023: Moonlight-Qt + ROCK 5C RKMPP/RGA/FFmpeg packaging,
    BUILD_ONLY_LIST stripping, GPL/LGPL source offers, and check_rootfs.py."""

    def _load_check_rootfs(self):
        check_dir = os.path.join(REPO, "image", "check")
        if check_dir not in sys.path:
            sys.path.insert(0, check_dir)
        import check_rootfs
        return check_rootfs

    def test_packages_moonlight_runtime_and_build_only_no_duplicates(self):
        check_rootfs = self._load_check_rootfs()
        pkgs_text = read("console", "pi", "steps", "packages.sh")
        console = check_rootfs.shell_array(pkgs_text, "PKGS_CONSOLE")
        moonlight = check_rootfs.shell_array(pkgs_text, "PKGS_MOONLIGHT")
        build = check_rootfs.shell_array(pkgs_text, "PKGS_BUILD")
        build_rk = check_rootfs.shell_array(pkgs_text, "PKGS_BUILD_ROCK5C")

        self.assertEqual(len(console), len(set(console)), "duplicate package in PKGS_CONSOLE")
        self.assertEqual(len(build), len(set(build)), "duplicate package in PKGS_BUILD")
        self.assertEqual(len(build_rk), len(set(build_rk)), "duplicate package in PKGS_BUILD_ROCK5C")
        self.assertTrue(set(console).isdisjoint(set(build) | set(build_rk)),
                        "build-only packages must not appear in PKGS_CONSOLE")
        for p in moonlight:
            self.assertIn(p, console)
        for want_rt in ("openssl", "avahi-utils", "libqt6waylandclient6", "libqt6svg6",
                        "qt6-svg-plugins", "libqt6quick6", "libqt6network6", "libavcodec61",
                        "libavutil59", "libswscale8", "libopus0", "libssl3t64", "libdrm2",
                        "libva2", "libva-drm2", "libva-wayland2"):
            self.assertIn(want_rt, console, f"missing moonlight runtime pkg {want_rt}")
        for want_build in ("qmake6", "qt6-base-dev", "qt6-declarative-dev", "qt6-svg-dev",
                           "qt6-wayland-dev", "libsdl2-ttf-dev", "libavcodec-dev",
                           "libavutil-dev", "libswscale-dev", "libssl-dev",
                           "libopus-dev", "libdrm-dev", "libva-dev", "cmake"):
            self.assertIn(want_build, build, f"missing moonlight build pkg {want_build}")
        for want_rk in ("meson", "ninja-build"):
            self.assertIn(want_rk, build_rk, f"missing rock5c build pkg {want_rk}")
        # Image mode must install board_build_pkgs inside the BUILD_ONLY_LIST diff window.
        img_block = pkgs_text[pkgs_text.index("before=$(installed_packages)"):]
        self.assertIn("board_build_pkgs", img_block)
        self.assertIn("PKGS_BUILD_ROCK5C", read("image", "customize.sh"))

    def test_runner_builds_moonlight_and_rock5c_hardware_decode_stack(self):
        runner = read("console", "pi", "steps", "runner.sh")
        self.assertIn("couchmix-moonlight", runner)
        self.assertIn("/usr/lib/couchmix/runtimes/bin/moonlight-qt", runner)
        self.assertIn("couchmix-moonlight-qt.stamp", runner)
        self.assertIn("https://github.com/moonlight-stream/moonlight-qt.git", runner)
        self.assertIn("v6.1.0", runner)
        self.assertRegex(runner, r'COUCHMIX_MOONLIGHT_COMMIT:-[0-9a-f]{40}',
                         "moonlight-qt must be pinned to a full 40-char commit SHA")
        self.assertIn("f786e94c7b2f943e24e65d7d74deb539b827fc84", runner)
        self.assertIn("mem_mb / 1536", runner)
        self.assertIn("-Wl,-z,max-page-size=16384", runner)
        self.assertIn("qmake6", runner)
        self.assertIn("mktemp -d -p /var/tmp couchmix-moonlight-qt.XXXXXX", runner)
        self.assertIn("GPL-3.0-or-later", runner)

        # Selective moonlight-qt submodules: skip ~300 MB Windows/macOS libs prebuilts and soundio.
        self.assertIn(
            'git -C "$mlbuild" submodule update --init --recursive --depth 1 -- moonlight-common-c/moonlight-common-c',
            runner,
        )
        self.assertIn(
            'git -C "$mlbuild" submodule update --init --depth 1 -- '
            'qmdnsengine/qmdnsengine h264bitstream/h264bitstream app/SDL_GameControllerDB',
            runner,
        )
        self.assertNotRegex(
            runner,
            r'(?m)git -C "\$mlbuild" submodule update --init --recursive --depth 1\s*$',
            "must not recursively fetch all moonlight-qt submodules including prebuilt libs",
        )
        code_lines = "\n".join(l for l in runner.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotRegex(code_lines, r'submodule update.*\blibs\b')
        self.assertNotRegex(code_lines, r'submodule update.*\bsoundio\b')

        # Atomic tree install helper (no in-place cp -a overwrites of mapped .so files).
        self.assertIn("runner_install_tree_atomic() {", runner)
        self.assertIn('mv -f "$dst_dir/$rel.new" "$dst_dir/$rel"', runner)
        self.assertIn('ln -sfn "$target" "$dst_dir/$rel"', runner)
        self.assertNotIn("cp -a", code_lines)

        # Phase 2 ROCK 5C hardware decode stack (mpp, librga, ffmpeg-rockchip 7.1)
        self.assertIn('if [ "$target_board" = rock5c ]; then', runner)
        self.assertIn("https://github.com/nyanmisaka/mpp.git", runner)
        self.assertIn("jellyfin-mpp", runner)
        self.assertRegex(runner, r'COUCHMIX_MPP_COMMIT:-[0-9a-f]{40}',
                         "mpp must be pinned to a full 40-char commit SHA")
        self.assertIn("848b885f95587994a53216e435f650041a894e31", runner)
        self.assertNotIn("8015136387712ad80257b01337fa36865823117e", runner)
        self.assertNotIn("rockchip-linux/mpp.git", runner)
        self.assertIn("librockchip_mpp", runner)
        self.assertIn("https://github.com/nyanmisaka/rk-mirrors.git", runner)
        self.assertRegex(runner, r'COUCHMIX_RGA_COMMIT:-[0-9a-f]{40}',
                         "librga must be pinned to a full 40-char commit SHA")
        self.assertIn("1d330cc28551943bed3380261a5a9c6fbd58ff53", runner)
        self.assertIn("librga", runner)
        self.assertIn("https://github.com/nyanmisaka/ffmpeg-rockchip.git", runner)
        self.assertIn("COUCHMIX_FFMPEG_ROCKCHIP_REF:-7.1", runner)
        self.assertRegex(runner, r'COUCHMIX_FFMPEG_ROCKCHIP_COMMIT:-[0-9a-f]{40}',
                         "ffmpeg-rockchip must be pinned to a full 40-char commit SHA")
        self.assertIn("0dc90ed512267173074e96ba0a129c3219fd355f", runner)
        self.assertNotIn("9f4b3ed30399f2fb84579c4597482940638e0442", runner)
        self.assertNotIn("--disable-postproc", runner)
        for flag in (
            "--enable-rkmpp",
            "--enable-rkrga",
            "--enable-rga",
            "--enable-libdrm",
            "--enable-swscale",
            "--disable-programs",
            "--disable-doc",
            "--disable-encoders",
            "--disable-muxers",
            "--disable-demuxers",
            "--disable-avdevice",
            "--disable-avformat",
            "--disable-avfilter",
            "--disable-decoders",
            "--enable-decoder=h264_rkmpp,hevc_rkmpp,av1_rkmpp,h264,hevc,opus,aac,pcm_s16le",
        ):
            self.assertIn(flag, runner, f"missing ffmpeg-rockchip flag {flag}")
        self.assertIn('/usr/lib/couchmix/runtimes', runner)
        self.assertIn('PKG_CONFIG_PATH="$rt_libdir/pkgconfig', runner)
        self.assertIn("-Wl,-rpath,$rt_libdir", runner)
        self.assertIn("LGPL-3.0-or-later", runner)

        # setup-calls/inside.sh stamps stay in sync with runner.sh, and *.calls include qt6-svg-plugins.
        inside_calls = read("image", "check", "setup-calls", "inside.sh")
        for needle in (
            "jellyfin-mpp:848b885f95587994a53216e435f650041a894e31:rkmpp-16k-v2",
            "7.1:0dc90ed512267173074e96ba0a129c3219fd355f:${mpp_stamp}:${rga_stamp}:rkmpp-dec-v2",
            "qt6-wayland-16k-rock5c:${ff_stamp}:v2",
            "qt6-wayland-16k-pi5:none:v2",
            "libswscale.so",
        ):
            self.assertIn(needle, inside_calls, f"setup-calls/inside.sh missing {needle}")
        for calls_name in ("devpi.calls", "image.calls", "rock5c.calls"):
            self.assertIn("qt6-svg-plugins", read("image", "check", "setup-calls", calls_name), calls_name)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_runner_install_tree_atomic_preserves_open_inode_and_updates_symlinks(self):
        tmp = tempfile.mkdtemp(prefix="m23-atomic-install-")
        self.addCleanup(shutil.rmtree, tmp)
        src = os.path.join(tmp, "stage")
        dst = os.path.join(tmp, "dst")
        os.makedirs(os.path.join(src, "lib", "pkgconfig"))
        os.makedirs(os.path.join(dst, "lib"))

        old_so = os.path.join(dst, "lib", "librockchip_mpp.so.1.0")
        with open(old_so, "wb") as f:
            f.write(b"OLD_LIBRARY_BYTES")
        old_ino = os.stat(old_so).st_ino
        os.symlink("librockchip_mpp.so.0.9", os.path.join(dst, "lib", "librockchip_mpp.so"))

        new_so = os.path.join(src, "lib", "librockchip_mpp.so.1.0")
        with open(new_so, "wb") as f:
            f.write(b"NEW_LIBRARY_BYTES")
        os.chmod(new_so, 0o755)
        with open(os.path.join(src, "lib", "pkgconfig", "rockchip_mpp.pc"), "w") as f:
            f.write("Name: rockchip_mpp\n")
        os.symlink("librockchip_mpp.so.1.0", os.path.join(src, "lib", "librockchip_mpp.so"))

        # Hold the old .so open as a running moonlight-qt process would.
        with open(old_so, "rb") as open_old:
            script = (
                "set -euo pipefail\n"
                "live() { false; }\n"
                f'. "{STEPS}/runner.sh"\n'
                f'runner_install_tree_atomic "{src}" "{dst}"\n'
            )
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # Open file descriptor still reads untouched old bytes from old inode.
            self.assertEqual(open_old.read(), b"OLD_LIBRARY_BYTES")

        new_stat = os.stat(old_so)
        self.assertNotEqual(new_stat.st_ino, old_ino, "atomic install must replace with a new inode")
        self.assertEqual(new_stat.st_mode & 0o777, 0o755)
        with open(old_so, "rb") as f:
            self.assertEqual(f.read(), b"NEW_LIBRARY_BYTES")
        self.assertEqual(os.readlink(os.path.join(dst, "lib", "librockchip_mpp.so")), "librockchip_mpp.so.1.0")
        self.assertFalse(os.path.exists(old_so + ".new"))
        with open(os.path.join(dst, "lib", "pkgconfig", "rockchip_mpp.pc")) as f:
            self.assertEqual(f.read(), "Name: rockchip_mpp\n")

    @unittest.skipUnless(shutil.which("sh"), "needs sh")
    def test_firstboot_rock5c_cma_upgrade_by_ram(self):
        firstboot_sh = os.path.join(REPO, "image", "firstboot", "couchmix-firstboot")

        def run_firstboot(mem_kb, extraargs, board="rock5c"):
            tmp = tempfile.mkdtemp(prefix="m23-firstboot-cma-")
            self.addCleanup(shutil.rmtree, tmp)
            stubs = os.path.join(tmp, "bin")
            os.makedirs(stubs)
            for name in ("systemd-detect-virt", "ssh-keygen", "loginctl", "systemctl"):
                p = os.path.join(stubs, name)
                with open(p, "w") as f:
                    f.write("#!/bin/sh\nexit 0\n")
                os.chmod(p, 0o755)
            armbian = os.path.join(tmp, "armbianEnv.txt")
            with open(armbian, "w") as f:
                f.write(
                    "verbosity=1\n"
                    "overlay_prefix=rockchip-rk3588\n"
                    "overlays=panthor-gpu\n"
                    f"extraargs={extraargs}\n"
                )
            meminfo = os.path.join(tmp, "meminfo")
            with open(meminfo, "w") as f:
                f.write(f"MemTotal:       {mem_kb} kB\n")
            release = os.path.join(tmp, "couchmix-release")
            with open(release, "w") as f:
                f.write(f"IMAGE=test-img\nBOARD={board}\n")
            log = os.path.join(tmp, "firstboot.log")
            env = {
                "PATH": f"{stubs}:{os.environ['PATH']}",
                "ARMBIAN_ENV": armbian,
                "CM_MEMINFO": meminfo,
                "CM_RELEASE": release,
                "LOG": log,
            }
            r = subprocess.run(["sh", firstboot_sh, "couchmix"], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(armbian) as f:
                content = f.read()
            with open(log) as f:
                log_txt = f.read()
            return content, log_txt

        # 4 GB+ ROCK 5C upgrades default cma=256M -> cma=512M.
        content, log_txt = run_firstboot(3950000, "cgroup_enable=memory video=HDMI-A-1:1920x1080@60 cma=256M quiet")
        self.assertIn("extraargs=cgroup_enable=memory video=HDMI-A-1:1920x1080@60 cma=512M quiet\n", content)
        self.assertIn("upgraded ROCK 5C CMA from cma=256M to cma=512M", log_txt)

        # 2 GB ROCK 5C keeps cma=256M untouched.
        content, log_txt = run_firstboot(1980000, "cgroup_enable=memory cma=256M quiet")
        self.assertIn("extraargs=cgroup_enable=memory cma=256M quiet\n", content)
        self.assertNotIn("upgraded ROCK 5C CMA", log_txt)

        # Custom user cma=384M on 4 GB+ ROCK 5C is left untouched.
        content, log_txt = run_firstboot(4096000, "cgroup_enable=memory cma=384M quiet")
        self.assertIn("extraargs=cgroup_enable=memory cma=384M quiet\n", content)
        self.assertNotIn("upgraded ROCK 5C CMA", log_txt)

        # Non-rock5c board leaves armbianEnv.txt alone.
        content, log_txt = run_firstboot(4096000, "cgroup_enable=memory cma=256M quiet", board="pi5")
        self.assertIn("extraargs=cgroup_enable=memory cma=256M quiet\n", content)
        self.assertNotIn("upgraded ROCK 5C CMA", log_txt)

    def test_customize_verifies_moonlight_rock5c_libs_cma_and_source_offers(self):
        custom = read("image", "customize.sh")
        for needle in (
            "bin/moonlight-qt",
            "librockchip_mpp librga libavcodec libavutil libswscale",
            "/usr/lib/couchmix/runtimes/lib/libavcodec",
            "source-offers.tsv",
            "SOURCE_OFFERS_DIR=/usr/share/doc/couchmix/source-offers",
            "req_offers=(moonlight-qt)",
            "req_offers+=(mpp librga ffmpeg-rockchip)",
            "^cma=[0-9]\\+M$",
        ):
            self.assertIn(needle, custom, f"customize.sh missing {needle}")

    def _make_fake_rootfs(self, board, extraargs="cgroup_enable=memory video=HDMI-A-1:1920x1080@60 cma=256M quiet",
                          include_moonlight=True, include_rk_libs=True, include_offers=True,
                          leaked_build_pkgs=(), missing_pkgs=(), missing_adapters=()):
        tmp = tempfile.mkdtemp(prefix=f"m23-rootfs-{board}-")
        self.addCleanup(shutil.rmtree, tmp)
        root = os.path.join(tmp, "root")
        boot = os.path.join(tmp, "boot")
        records = os.path.join(tmp, "records")
        for d in (
            os.path.join(root, "home/couchmix/couchmix/lib"),
            os.path.join(root, "home/couchmix/couchmix-console"),
            os.path.join(root, "home/couchmix/couchmix-launcher"),
            os.path.join(root, "home/couchmix/couchmix-system"),
            os.path.join(root, "usr/lib/couchmix/runtimes/bin"),
            os.path.join(root, "usr/lib/couchmix/runtimes/lib"),
            os.path.join(root, "usr/lib/aarch64-linux-gnu"),
            os.path.join(root, "usr/share/doc/couchmix/source-offers"),
            os.path.join(root, "var/lib/dpkg"),
            os.path.join(root, "etc/NetworkManager/system-connections"),
            os.path.join(root, "var/lib/apt/lists"),
            os.path.join(root, "tmp"),
            os.path.join(root, "var/tmp"),
            os.path.join(root, "var/log"),
            boot,
            records,
        ):
            os.makedirs(d, exist_ok=True)
        for d in ("couchmix-console", "couchmix-launcher", "couchmix-system"):
            with open(os.path.join(root, "home/couchmix", d, "REVISION"), "w") as f:
                f.write("deadbeef\n")
        with open(os.path.join(root, "etc/couchmix-release"), "w") as f:
            f.write(f"IMAGE=test\nBOARD={board}\nREVISION=deadbeef\nRUNTIME=couchmix-1\n")
        with open(os.path.join(root, "etc/group"), "w") as f:
            f.write("root:x:0:\npolkitd:x:999:\n")
        with open(os.path.join(root, "home/couchmix/couchmix/lib/couchmix-shim.so"), "wb") as f:
            f.write(b"\x7fELF")
        adapters = read("console", "runner", "runtimes", "adapters.list").splitlines()
        binaries = [name for name in adapters if name not in missing_adapters]
        binaries.append("bin/tic80")
        if include_moonlight:
            binaries.append("bin/moonlight-qt")
        else:
            binaries.remove("couchmix-moonlight")
        for binary in binaries:
            rel = f"usr/lib/couchmix/runtimes/{binary}"
            p = os.path.join(root, rel)
            with open(p, "wb") as f:
                f.write(b"\x7fELF")
            os.chmod(p, 0o755)
        if board == "rock5c" and include_rk_libs:
            for lib in ("librockchip_mpp.so.1", "librga.so.2", "libavcodec.so.61", "libavutil.so.59", "libswscale.so.8"):
                with open(os.path.join(root, "usr/lib/couchmix/runtimes/lib", lib), "wb") as f:
                    f.write(b"\x7fELF")
        if include_offers:
            offers = [("moonlight-qt", "GPL-3.0-or-later", "https://github.com/moonlight-stream/moonlight-qt.git", "v6.1.0", "f786e94", "/usr/lib/couchmix/runtimes/bin/moonlight-qt")]
            if board == "rock5c":
                offers += [
                    ("mpp", "Apache-2.0", "https://github.com/nyanmisaka/mpp.git", "jellyfin-mpp", "848b885", "/usr/lib/couchmix/runtimes/lib"),
                    ("librga", "Apache-2.0", "https://github.com/nyanmisaka/rk-mirrors.git", "jellyfin-rga", "1d330cc", "/usr/lib/couchmix/runtimes/lib"),
                    ("ffmpeg-rockchip", "LGPL-3.0-or-later", "https://github.com/nyanmisaka/ffmpeg-rockchip.git", "7.1", "0dc90ed", "/usr/lib/couchmix/runtimes/lib"),
                ]
            tsv_lines = ["component\tlicense\trepo\tref\tcommit\tinstall_path"]
            for comp, lic, repo_url, ref, commit, path in offers:
                with open(os.path.join(root, "usr/share/doc/couchmix/source-offers", f"{comp}.txt"), "w") as f:
                    f.write(
                        f"COMPONENT={comp}\nLICENSE={lic}\nREPO={repo_url}\nREF={ref}\n"
                        f"COMMIT={commit}\nINSTALL_PATH={path}\n"
                        f"SOURCE_OFFER=Available at {repo_url} ({commit}).\n"
                    )
                tsv_lines.append(f"{comp}\t{lic}\t{repo_url}\t{ref}\t{commit}\t{path}")
            with open(os.path.join(root, "usr/share/doc/couchmix/source-offers.tsv"), "w") as f:
                f.write("\n".join(tsv_lines) + "\n")
        if board == "pi5":
            with open(os.path.join(boot, "cmdline.txt"), "w") as f:
                f.write("console=tty1 resize cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet\n")
        else:
            with open(os.path.join(boot, "armbianEnv.txt"), "w") as f:
                f.write(
                    "verbosity=1\nconsole=serial\noverlay_prefix=rockchip-rk3588\n"
                    f"overlays=panthor-gpu\nextraargs={extraargs}\n"
                )
            fw = os.path.join(root, "usr/lib/firmware/arm/mali/arch10.8")
            os.makedirs(fw, exist_ok=True)
            open(os.path.join(fw, "mali_csffw.bin"), "wb").close()
            dkms_dir = os.path.join(root, "usr/lib/modules/6.1.115/updates/dkms")
            os.makedirs(dkms_dir, exist_ok=True)
            open(os.path.join(dkms_dir, "aic8800_fdrv_usb.ko"), "wb").close()
            open(os.path.join(dkms_dir, "aic_btusb_usb.ko"), "wb").close()

        # Populate dpkg/status with console + launcher + base packages (+ any leaked build pkgs).
        check_rootfs = self._load_check_rootfs()
        pkgs_text = read("console", "pi", "steps", "packages.sh")
        want_pkgs = set(check_rootfs.shell_array(pkgs_text, "PKGS_CONSOLE"))
        if board == "rock5c":
            want_pkgs.update(check_rootfs.shell_array(pkgs_text, "PKGS_ROCK5C"))
        for line in read("launcher", "packages.txt").splitlines():
            s = line.strip()
            if s and not s.startswith("#"):
                want_pkgs.add(s)
        want_pkgs.update(("openssh-server", "sudo", "iw", "avahi-daemon", "polkitd", "tzdata", "wireless-regdb"))
        want_pkgs.update(leaked_build_pkgs)
        want_pkgs.difference_update(missing_pkgs)
        with open(os.path.join(root, "var/lib/dpkg/status"), "w") as f:
            for p in sorted(want_pkgs):
                f.write(f"Package: {p}\nStatus: install ok installed\nVersion: 1.0\n\n")
        build_only = list(check_rootfs.shell_array(pkgs_text, "PKGS_BUILD"))
        if board == "rock5c":
            build_only += check_rootfs.shell_array(pkgs_text, "PKGS_BUILD_ROCK5C")
        with open(os.path.join(records, "build-only-packages.txt"), "w") as f:
            f.write("\n".join(build_only) + "\n")
        return root, boot, records

    def test_check_rootfs_pi5_and_rock5c_pass_and_detect_regressions(self):
        check_rootfs = self._load_check_rootfs()

        def run_checks(board, rpath_ok=True, **kwargs):
            root, boot, records = self._make_fake_rootfs(board, **kwargs)
            img = check_rootfs.Image(root, boot)

            def fake_run(*argv):
                if argv[0] == "ldd":
                    target = argv[1]
                    out = "\tlibc.so.6 => /lib/aarch64-linux-gnu/libc.so.6\n"
                    if target.endswith("/couchmix-web"):
                        out += "\tlibWPEWebKit-2.0.so.1 => /usr/lib/aarch64-linux-gnu/libWPEWebKit-2.0.so.1\n"
                    if target.endswith("/moonlight-qt") and board == "rock5c" and rpath_ok:
                        out += "\tlibavcodec.so.61 => /usr/lib/couchmix/runtimes/lib/libavcodec.so.61\n"
                    return subprocess.CompletedProcess(argv, 0, out, "")
                return subprocess.CompletedProcess(argv, 0, "ok\n", "")

            seen = {}
            def capture(status, name, detail=""):
                seen[name] = (status, detail)

            with mock.patch.object(img, "run", side_effect=fake_run), \
                 mock.patch.object(check_rootfs, "report", side_effect=capture), \
                 mock.patch.object(check_rootfs, "UID", os.getuid()):
                check_rootfs.check_code(img, REPO, board)
                check_rootfs.check_packages(img, REPO, records, None, board)
                check_rootfs.check_system(img, REPO, board)
            return seen

        # Happy path: pi5
        pi5 = run_checks("pi5")
        for key in (
            "built-in runtime /usr/lib/couchmix/runtimes/couchmix-moonlight present",
            "built-in runtime /usr/lib/couchmix/runtimes/bin/moonlight-qt present",
            "source-offer metadata moonlight-qt (GPL-3.0)",
            "source-offers.tsv lists moonlight-qt",
            "the console's packages",
            "qt6-svg-plugins installed (Moonlight SVG icons)",
            "the build's packages gone, but libraries the image uses",
            "no qmake6",
            "no qt6-base-dev",
            "no libavcodec-dev",
        ):
            self.assertEqual(pi5[key][0], "PASS", f"pi5 {key}: {pi5[key]}")

        # Happy path: rock5c
        rk = run_checks("rock5c")
        for key in (
            "built-in runtime /usr/lib/couchmix/runtimes/couchmix-moonlight present",
            "built-in runtime /usr/lib/couchmix/runtimes/bin/moonlight-qt present",
            "moonlight-qt links private ROCK 5C ffmpeg-rockchip via RPATH",
            "ROCK 5C hardware decode library librockchip_mpp present",
            "ROCK 5C hardware decode library librga present",
            "ROCK 5C hardware decode library libavcodec present",
            "ROCK 5C hardware decode library libavutil present",
            "ROCK 5C hardware decode library libswscale present",
            "source-offer metadata moonlight-qt (GPL-3.0)",
            "source-offer metadata mpp (Apache-2.0)",
            "source-offer metadata librga (Apache-2.0)",
            "source-offer metadata ffmpeg-rockchip (LGPL-3.0)",
            "source-offers.tsv lists ffmpeg-rockchip",
            "armbianEnv.txt extraargs single cma=<N>M reservation",
            "the console's packages",
            "qt6-svg-plugins installed (Moonlight SVG icons)",
            "the build's packages gone, but libraries the image uses",
            "no meson",
            "no ninja-build",
            "no qmake6",
        ):
            self.assertEqual(rk[key][0], "PASS", f"rock5c {key}: {rk[key]}")

        # Regressions must FAIL cleanly.
        bad_rk = run_checks(
            "rock5c",
            rpath_ok=False,
            include_rk_libs=False,
            include_offers=False,
            extraargs="cgroup_enable=memory video=HDMI-A-1:1920x1080@60 cma=256M cma=512M quiet",
            leaked_build_pkgs=("qmake6", "meson", "qt6-base-dev"),
            missing_pkgs=("qt6-svg-plugins",),
            missing_adapters=("couchmix-godot", "couchmix-ruffle", "couchmix-portmaster"),
        )
        for fail_key in (
            "built-in runtime /usr/lib/couchmix/runtimes/couchmix-godot present",
            "built-in runtime /usr/lib/couchmix/runtimes/couchmix-ruffle present",
            "built-in runtime /usr/lib/couchmix/runtimes/couchmix-portmaster present",
            "moonlight-qt links private ROCK 5C ffmpeg-rockchip via RPATH",
            "ROCK 5C hardware decode library librockchip_mpp present",
            "source-offer metadata moonlight-qt (GPL-3.0)",
            "source-offer metadata ffmpeg-rockchip (LGPL-3.0)",
            "armbianEnv.txt extraargs single cma=<N>M reservation",
            "the console's packages",
            "qt6-svg-plugins installed (Moonlight SVG icons)",
            "the build's packages gone, but libraries the image uses",
            "no qmake6",
            "no meson",
            "no qt6-base-dev",
        ):
            self.assertEqual(bad_rk[fail_key][0], "FAIL", f"expected FAIL for {fail_key}: {bad_rk[fail_key]}")


if __name__ == "__main__":
    unittest.main()
