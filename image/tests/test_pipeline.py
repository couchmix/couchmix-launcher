#!/usr/bin/env python3
"""The image pipeline's scripts, read rather than run: no Docker needed.

  python3 -m unittest discover -s image/tests        (from the repo root)

setup.sh and image/customize.sh share console/pi/steps; these check they
still agree (every step, in the same order, the development console's own
left out of the image), that the image lays the code out as deploy.sh does,
that the base image is pinned to downloads.raspberrypi.com, and that image
mode won't run on a console. The image itself is checked by
image/check-rootfs.sh and image/test-firstboot.sh.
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
        """image/check/setup-calls.sh's (Docker) record: the dev Pi marked,
        a console from the image not."""
        devpi = read("image", "check", "setup-calls", "devpi.calls")
        image = read("image", "check", "setup-calls", "image.calls")
        self.assertIn("devmode/install.sh couchmix --setup-sh", devpi)
        self.assertNotIn("--setup-sh", image)
        self.assertIn("devmode/install.sh couchmix ", image)
        self.assertTrue(devpi.rstrip().endswith("exit 0") and image.rstrip().endswith("exit 0"))
        for calls in (devpi, image):
            # uinput on every console since milestone 021: couchmix-input
            # clones the pads a game plays with, and their nodes are made
            # where the game's jail sees them.
            self.assertIn("60-couchmix-uinput.rules", calls)
            self.assertIn("71-couchmix-pads.rules", calls)
            self.assertIn("/etc/polkit-1/rules.d/50-couchmix-timedate.rules", calls, "the time zone's rule, on both")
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
        """Decided 2026-10-08: purged from the image, with what only it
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
        pin, no libnode, no runner build in the image."""
        for path in (("console", "pi", "setup.sh"), ("image", "customize.sh")):
            text = read(*path)
            for word in ("WASMCART", "LIBNODE", "wasmcart-native", "libnode"):
                self.assertNotIn(word, text, "/".join(path))
        runner = read("console", "pi", "steps", "runner.sh")
        for word in ("git clone", "cmake", "curl"):
            self.assertNotIn(word, runner, "nothing fetched or built but the shim")

    def test_the_shim_is_built_and_stamped(self):
        runner = read("console", "pi", "steps", "runner.sh")
        self.assertIn("make -s -C", runner)
        self.assertIn("couchmix-shim.stamp", runner)
        self.assertIn("RUNTIME=couchmix-1", read("image", "customize.sh"), "recorded in /etc/couchmix-release")
        packages = read("console", "pi", "steps", "packages.sh")
        for pkg in ("bubblewrap", "python3-seccomp", "libsdl2-2.0-0", "libsdl3-0"):
            self.assertIn(pkg, packages)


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
    def test_the_base_image_is_pinned(self):
        text = read("image", "build.sh")
        url = re.search(r"^BASE_URL=(\S+)$", text, re.M).group(1)
        sha = re.search(r"^BASE_SHA256=(\S+)$", text, re.M).group(1)
        self.assertTrue(url.startswith("https://downloads.raspberrypi.com/raspios_lite_arm64/images/"), url)
        self.assertRegex(url, r"/\d{4}-\d{2}-\d{2}-raspios-trixie-arm64-lite\.img\.xz$")
        self.assertRegex(sha, r"^[0-9a-f]{64}$")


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


if __name__ == "__main__":
    unittest.main()
