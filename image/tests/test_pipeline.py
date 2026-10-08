#!/usr/bin/env python3
"""The image pipeline's scripts, read rather than run: no Docker needed.

  python3 -m unittest discover -s image/tests        (from the repo root)

setup.sh and image/customize.sh share spike/pi/steps; these check they
still agree (every step, in the same order, the development console's own
left out of the image), that the image lays the code out as deploy.sh does,
that the base image is pinned to downloads.raspberrypi.com, and that image
mode won't run on a console. The image itself is checked by
image/check-rootfs.sh and image/test-firstboot.sh.
"""

import os
import re
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STEPS = os.path.join(REPO, "spike", "pi", "steps")


def read(*path):
    with open(os.path.join(REPO, *path)) as f:
        return f.read()


def defined(name):
    """The step_* functions a step file defines, in order."""
    return re.findall(r"^(step_\w+)\(\) \{", read("spike", "pi", "steps", name), re.M)


def called(text):
    """The step_* calls in a script, in order (lines that are only a call)."""
    return re.findall(r"^(step_\w+)$", text, re.M)


def excludes(text, dest):
    """The --exclude patterns of the rsync that copies to DEST/ (couchmix-spike, say)."""
    for line in text.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("rsync") and f"{dest}/" in line:
            return sorted(p.strip("'\"") for p in re.findall(r"--exclude\s+(\S+)", line))
    raise AssertionError(f"no rsync to {dest}/")


class Steps(unittest.TestCase):
    def setUp(self):
        self.files = sorted(f for f in os.listdir(STEPS) if f.endswith(".sh") and f != "lib.sh")
        self.all = [s for f in self.files for s in defined(f)]
        self.dev = defined("dev.sh")
        self.setup = called(read("spike", "pi", "setup.sh"))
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
        for script, want in ((read("spike", "pi", "setup.sh"), names),
                             (read("image", "customize.sh"), [n for n in names if n != "dev"])):
            self.assertIn('/lib.sh"', script)
            m = re.search(r"^for f in ([\w ]+); do$", script, re.M)
            self.assertEqual(sorted(m.group(1).split()), sorted(want))

    def test_the_steps_dont_touch_ssh_or_sudo(self):
        """The dev Pi runs these: nothing in them may stop SSH or change
        sudo. (The image's own SSH and sudo changes are customize.sh's.)"""
        for f in self.files + ["lib.sh"]:
            text = read("spike", "pi", "steps", f)
            code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
            for bad in (r"\bssh(d)?(\.service|\.socket)?\b.*\b(stop|disable|mask)\b",
                        r"\b(stop|disable|mask)\b.*\bssh", r"sudoers", r"gpasswd", r"deluser"):
                self.assertIsNone(re.search(bad, code), f"{f}: {bad}")

    def test_only_setup_sh_marks_a_dev_console(self):
        """setup.sh's console keeps developer mode on for good (the dev Pi
        must never lose SSH or sudo); the image's can turn it off."""
        text = read("spike", "pi", "steps", "helpers.sh")
        self.assertRegex(text, r'if live; then\n\s+sudo sh "\$install" "\$CM_USER" --setup-sh\n'
                               r'\s+else\n\s+sh "\$install" "\$CM_USER"\n')
        self.assertEqual(text.count("--setup-sh"), 2, "the call, and its comment")

    def test_the_runner_pin_is_read_from_setup(self):
        setup = read("spike", "pi", "setup.sh")
        for var in ("LIBNODE_VERSION", "WASMCART_NATIVE_REPO", "WASMCART_NATIVE_REV"):
            self.assertRegex(setup, rf"\n{var}=\S+\n")
        self.assertIn("LIBNODE_VERSION|WASMCART_NATIVE_REPO|WASMCART_NATIVE_REV", read("image", "customize.sh"))


class Layout(unittest.TestCase):
    def test_the_image_copies_the_code_as_deploy_does(self):
        deploy = read("spike", "pi", "deploy.sh")
        image = read("image", "customize.sh")
        for dest in ("couchmix-spike", "couchmix-launcher", "couchmix-system"):
            self.assertEqual(excludes(image, dest), excludes(deploy, dest), dest)

    def test_install_pi_has_an_image_mode(self):
        text = read("launcher", "install-pi.sh")
        self.assertIn("--image) IMAGE=1", text)
        # No sudo but through $SUDO, which --image empties.
        code = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        self.assertEqual([l for l in code if re.search(r"(^|\s)sudo\s", l)], [])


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
