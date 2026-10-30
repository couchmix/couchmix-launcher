#!/usr/bin/env python3
"""Milestone 011's boot changes in console/pi/setup.sh, off the Pi.

  tests/run-scope-tests.sh test_boot          (from console/: the systemd sim)

SetupBoot runs setup.sh's "boot time" step (step_boot_time in
pi/steps/boot.sh, which the SD card image runs too) against a fake root: it
needs bash and GNU sed, so Linux. GettyRetries needs a systemd user manager: it
starts a stand-in for getty@ with Debian's restart settings and the drop-in
setup.sh installs on the Pi, and makes "labwc" fail until "vc4" appears, as
it does when the autologin wins the race with the display's DRM device.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STEP = os.path.join(CONSOLE, "pi", "steps", "boot.sh")
DROPIN = os.path.join(CONSOLE, "pi", "boot", "getty-tty1.conf")
OLD_DROPIN = "[Service]\nType=simple\n"  # what m11-boot installed first

# Trixie's /usr/lib/systemd/system/systemd-user-sessions.service, its
# ExecStart moved into the fake root.
VENDOR = """#  SPDX-License-Identifier: LGPL-2.1-or-later

[Unit]
Description=Permit User Sessions
Documentation=man:systemd-user-sessions.service(8)
After=remote-fs.target nss-user-lookup.target network.target home.mount

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart={root}/lib/systemd-user-sessions start
ExecStop={root}/lib/systemd-user-sessions stop
"""


def boot_section():
    """step_boot_time's definition."""
    with open(STEP) as f:
        text = f.read()
    start = text.index("step_boot_time() {")
    return text[start:text.index("\nstep_watchdog() {", start)]


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "needs bash and GNU sed")
class SetupBoot(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m11-boot-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for d in ("etc/cloud", "etc/systemd/system", "usr/lib/systemd/system", "lib", "boot"):
            os.makedirs(os.path.join(self.root, d))
        self.exe = self.path("lib/systemd-user-sessions")
        self.write("lib/systemd-user-sessions", "#!/bin/sh\n")
        os.chmod(self.exe, 0o755)
        self.write("usr/lib/systemd/system/systemd-user-sessions.service", VENDOR.format(root=self.root))
        self.write("boot/cmdline.txt", "console=tty1 root=PARTUUID=x rootwait cgroup_enable=memory")
        self.ours = self.path("etc/systemd/system/systemd-user-sessions.service")
        self.dropin = self.path("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf")

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write(self, rel, text):
        with open(self.path(rel), "w") as f:
            f.write(text)

    def read(self, rel):
        with open(self.path(rel)) as f:
            return f.read()

    def run_section(self, live=True):
        """The step with its absolute paths under the fake root, sudo
        running the command itself and systemctl doing nothing; live=False
        as the image's build runs it. -> (output, need_reboot)."""
        body = boot_section()
        for p in ("/usr/lib/systemd/system/", "/etc/"):
            body = body.replace(p, self.root + p)
        script = ("set -euo pipefail\n"
                  "say() { printf '== %s\\n' \"$*\"; }\n"
                  "sudo() { [ \"$1\" = systemctl ] || \"$@\"; }\n"
                  f"live() {{ {'true' if live else 'false'}; }}\n"
                  f"CONSOLE={CONSOLE}\nCMDLINE={self.path('boot/cmdline.txt')}\nneed_reboot=0\n"
                  + body + "\nstep_boot_time\necho need_reboot=$need_reboot\n")
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = r.stdout
        return out, out.rstrip().endswith("need_reboot=1")

    def test_first_run_then_nothing(self):
        out, reboot = self.run_section()
        self.assertTrue(reboot, out)
        self.assertTrue(os.path.exists(self.path("etc/cloud/cloud-init.disabled")))
        with open(DROPIN) as f:
            self.assertEqual(self.read("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf"), f.read())
        ours = self.read("etc/systemd/system/systemd-user-sessions.service")
        self.assertTrue(ours.startswith("# Made by couchmix-console/pi/setup.sh"), ours)
        self.assertIn("After=remote-fs.target nss-user-lookup.target home.mount\n", ours)
        self.assertNotIn("network.target", ours.split("\n", 1)[1])
        self.assertEqual(ours.split("\n", 1)[1].replace(" home.mount", " network.target home.mount"),
                         VENDOR.format(root=self.root))
        self.assertEqual(self.read("boot/cmdline.txt").split().count("quiet"), 1)
        self.assertNotIn("WARNING", out)
        # Again: nothing to do, nothing to reboot for.
        before = {p: os.stat(p).st_mtime_ns for p in (self.ours, self.dropin, self.path("boot/cmdline.txt"))}
        out, reboot = self.run_section()
        self.assertFalse(reboot, out)
        self.assertNotIn("WARNING", out)
        self.assertEqual({p: os.stat(p).st_mtime_ns for p in before}, before)
        self.assertEqual(self.read("boot/cmdline.txt").split().count("quiet"), 1)

    def test_the_image_gets_the_same(self):
        """In the image's chroot (live false) the step makes the same files,
        so setup.sh on a console from the image has nothing to change."""
        self.run_section(live=False)
        made = {p: self.read(p) for p in ("etc/systemd/system/systemd-user-sessions.service",
                                           "etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf",
                                           "boot/cmdline.txt")}
        self.assertTrue(os.path.exists(self.path("etc/cloud/cloud-init.disabled")))
        out, reboot = self.run_section()
        self.assertFalse(reboot, out)
        self.assertEqual({p: self.read(p) for p in made}, made)

    def test_the_first_drop_in_is_replaced(self):
        os.makedirs(os.path.dirname(self.dropin))
        self.write("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf", OLD_DROPIN)
        self.run_section()
        with open(DROPIN) as f:
            self.assertEqual(self.read("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf"), f.read())

    def test_a_changed_unit_is_followed(self):
        self.run_section()
        self.write("usr/lib/systemd/system/systemd-user-sessions.service",
                   VENDOR.format(root=self.root).replace("Type=oneshot\n", "Type=oneshot\nTimeoutSec=90\n"))
        out, reboot = self.run_section()
        self.assertTrue(reboot, out)
        self.assertIn("TimeoutSec=90\n", self.read("etc/systemd/system/systemd-user-sessions.service"))

    def test_one_that_cant_start_goes_back_to_the_packaged_unit(self):
        # Were the copy to name a program that isn't there, the unit would
        # fail, and /run/nologin would refuse every login, ssh's too.
        self.run_section()
        os.remove(self.exe)
        out, reboot = self.run_section()
        self.assertTrue(reboot, out)
        self.assertIn("the packaged unit is back", out)
        self.assertFalse(os.path.exists(self.ours))
        # Nor is one made when the packaged unit isn't there at all.
        os.remove(self.path("usr/lib/systemd/system/systemd-user-sessions.service"))
        out, _ = self.run_section()
        self.assertFalse(os.path.exists(self.ours))

    def test_someone_elses_copy_is_left_alone(self):
        self.write("etc/systemd/system/systemd-user-sessions.service", "[Unit]\nDescription=mine\n")
        os.remove(self.exe)
        out, _ = self.run_section()
        self.assertIn("left alone", out)
        self.assertEqual(self.read("etc/systemd/system/systemd-user-sessions.service"),
                         "[Unit]\nDescription=mine\n")


SCOPES = os.environ.get("COUCHMIX_TEST_SCOPE") == "1"

# getty@'s restart settings on the Pi (Debian's unit, systemd's defaults),
# around a "labwc" that exits at once until the display's device is there.
STAND_IN = """[Unit]
Description=Stand-in for getty@ (milestone 011's tests)
StartLimitIntervalSec=10
StartLimitBurst=5

[Service]
Type=idle
ExecStart=/bin/sh -c 'test -e %h/m11-vc4-%i || exit 1; exec sleep 300'
Restart=always
RestartSec=0
"""


@unittest.skipUnless(SCOPES, "needs a systemd user manager (tests/run-scope-tests.sh)")
class GettyRetries(unittest.TestCase):
    """labwc started before vc4 exits at once, and getty starts the autologin
    again: with getty's own settings, five starts in a fraction of a second
    and it gives up for good. The drop-in keeps it trying."""

    def setUp(self):
        self.home = os.path.expanduser("~")
        self.units = os.path.join(self.home, ".config", "systemd", "user")
        os.makedirs(self.units, exist_ok=True)
        self.template = os.path.join(self.units, "m11-getty@.service")
        with open(self.template, "w") as f:
            f.write(STAND_IN)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for inst in ("before", "after"):
            unit = f"m11-getty@{inst}.service"
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
            subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True)
            shutil.rmtree(os.path.join(self.units, unit + ".d"), True)
            try:
                os.remove(os.path.join(self.home, f"m11-vc4-{inst}"))
            except FileNotFoundError:
                pass
        os.remove(self.template)
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)

    def dropin(self, inst, text):
        d = os.path.join(self.units, f"m11-getty@{inst}.service.d")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "couchmix-boot.conf"), "w") as f:
            f.write(text)

    def show(self, inst):
        out = subprocess.run(["systemctl", "--user", "show", f"m11-getty@{inst}.service", "-p", "ActiveState",
                              "-p", "SubState", "-p", "Result", "-p", "NRestarts", "-p", "Type"],
                             capture_output=True, text=True).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def start_and_wait_for_vc4(self, inst, late_s):
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "start", "--no-block", f"m11-getty@{inst}.service"], check=True)
        time.sleep(late_s)
        open(os.path.join(self.home, f"m11-vc4-{inst}"), "w").close()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            s = self.show(inst)
            if s.get("SubState") == "running" or s.get("ActiveState") == "failed":
                break
            time.sleep(0.1)
        return self.show(inst)

    def test_before_it_gave_up_for_good(self):
        self.dropin("before", OLD_DROPIN)
        s = self.start_and_wait_for_vc4("before", 2.0)
        self.assertEqual(s["ActiveState"], "failed", s)
        time.sleep(1.5)  # vc4 is there now, and nothing tries again
        s = self.show("before")
        self.assertEqual(s["ActiveState"], "failed", s)
        self.assertLessEqual(int(s["NRestarts"]), 5, s)

    def test_the_drop_in_keeps_it_trying(self):
        with open(DROPIN) as f:
            self.dropin("after", f.read())
        s = self.start_and_wait_for_vc4("after", 2.5)
        self.assertEqual((s["ActiveState"], s["SubState"]), ("active", "running"), s)
        self.assertGreaterEqual(int(s["NRestarts"]), 2, s)
        self.assertEqual(s["Type"], "simple")


if __name__ == "__main__":
    unittest.main()
