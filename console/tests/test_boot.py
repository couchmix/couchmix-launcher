#!/usr/bin/env python3
"""Milestone 011's and ROCK 5C's boot changes in console/pi/setup.sh, off the device.

  tests/run-scope-tests.sh test_boot          (from console/: the systemd sim)
  python3 console/tests/test_boot.py          (portable: runs on Linux and macOS)

SetupBoot, SetupBootRock5c, and SetupBootExtlinux run setup.sh's boot steps
(step_memory_cgroup, step_console_mode, and step_boot_time in pi/steps/boot.sh,
which the OS image runs too) against a fake root across Raspberry Pi OS
cmdline.txt, Armbian armbianEnv.txt, and U-Boot extlinux.conf. GettyRetries
needs a systemd user manager: it starts a stand-in for getty@ with Debian's
restart settings and the drop-in setup.sh installs, and makes "labwc" fail
until "vc4" appears, as it does when the autologin wins the race with the
display's DRM device.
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
    """boot.sh's helpers and boot steps (everything before step_watchdog)."""
    with open(STEP) as f:
        text = f.read()
    return text[:text.index("\nstep_watchdog() {")]


@unittest.skipUnless(bool(shutil.which("bash")), "needs bash")
class SetupBoot(unittest.TestCase):
    BOARD = "pi5"

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m11-boot-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for d in ("etc/cloud", "etc/systemd/system", "usr/lib/systemd/system", "lib", "boot", "sys/fs/cgroup"):
            os.makedirs(os.path.join(self.root, d))
        self.exe = self.path("lib/systemd-user-sessions")
        self.write("lib/systemd-user-sessions", "#!/bin/sh\n")
        os.chmod(self.exe, 0o755)
        self.write("usr/lib/systemd/system/systemd-user-sessions.service", VENDOR.format(root=self.root))
        self.write("sys/fs/cgroup/cgroup.controllers", "cpuset cpu io memory pids\n")
        self.init_boot_files()
        self.ours = self.path("etc/systemd/system/systemd-user-sessions.service")
        self.dropin = self.path("etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf")

    def init_boot_files(self):
        self.write("boot/cmdline.txt", "console=tty1 root=PARTUUID=x rootwait cgroup_enable=memory")

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write(self, rel, text):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "w") as f:
            f.write(text)

    def read(self, rel):
        with open(self.path(rel)) as f:
            return f.read()

    def run_section(self, live=True, steps=("step_boot_time",), board=None, env_extra=None):
        """Run the requested step(s) with absolute paths under the fake root,
        sudo running the command itself (with portable install -D handling for
        macOS BSD install) and systemctl doing nothing; live=False as the
        image's build runs it. -> (output, need_reboot)."""
        body = boot_section()
        for p in ("/usr/lib/systemd/system/", "/etc/", "/sys/fs/cgroup/"):
            body = body.replace(p, self.root + p)
        chosen_board = board or self.BOARD
        calls = "\n".join(steps)
        script = (
            "set -euo pipefail\n"
            "say() { printf '== %s\\n' \"$*\"; }\n"
            "sudo() {\n"
            "  if [ \"$1\" = systemctl ]; then return 0; fi\n"
            "  if [ \"$1\" = install ] && [ \"${2:-}\" = -D ]; then\n"
            "    mkdir -p \"$(dirname \"${!#}\")\"\n"
            "    shift 2\n"
            "    install \"$@\"\n"
            "    return\n"
            "  fi\n"
            "  \"$@\"\n"
            "}\n"
            f"live() {{ {'true' if live else 'false'}; }}\n"
            f"board() {{ printf '%s\\n' '{chosen_board}'; }}\n"
            f"CONSOLE={CONSOLE}\n"
            f"CMDLINE={self.path('boot/cmdline.txt')}\n"
            f"ARMBIAN_ENV={self.path('boot/armbianEnv.txt')}\n"
            f"EXTLINUX_CONF={self.path('boot/extlinux/extlinux.conf')}\n"
            "need_reboot=0\n"
            + body + f"\n{calls}\necho need_reboot=$need_reboot\n"
        )
        run_env = dict(os.environ)
        if env_extra:
            run_env.update(env_extra)
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, env=run_env)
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

    def test_pi5_all_boot_steps_and_custom_video_preserved(self):
        self.write("boot/cmdline.txt", "console=tty1 root=PARTUUID=x rootwait video=HDMI-A-1:1280x720@60")
        self.write("sys/fs/cgroup/cgroup.controllers", "cpuset cpu io pids\n")
        steps = ("step_memory_cgroup", "step_console_mode", "step_boot_time")
        out, reboot = self.run_section(live=False, steps=steps)
        self.assertTrue(reboot, out)
        words = self.read("boot/cmdline.txt").split()
        self.assertEqual(words.count("cgroup_enable=memory"), 1)
        self.assertEqual(words.count("quiet"), 1)
        self.assertIn("video=HDMI-A-1:1280x720@60", words)
        self.assertNotIn("video=HDMI-A-1:1920x1080@60", words)
        self.assertFalse(any(w.startswith("cma=") for w in words), f"pi5 must not add cma=: {words}")
        # Once memory cgroup is active after reboot, a second live run changes nothing.
        self.write("sys/fs/cgroup/cgroup.controllers", "cpuset cpu io memory pids\n")
        time.sleep(0.01)
        before = os.stat(self.path("boot/cmdline.txt")).st_mtime_ns
        out, reboot = self.run_section(live=True, steps=steps)
        self.assertFalse(reboot, out)
        self.assertEqual(os.stat(self.path("boot/cmdline.txt")).st_mtime_ns, before)


@unittest.skipUnless(bool(shutil.which("bash")), "needs bash")
class SetupBootRock5c(SetupBoot):
    BOARD = "rock5c"

    def init_boot_files(self):
        self.write(
            "boot/armbianEnv.txt",
            "verbosity=4\n"
            "bootlogo=true\n"
            "console=both\n"
            "rootdev=UUID=11111111-2222-3333-4444-555555555555\n"
            "rootfstype=ext4\n"
            "overlays=rk3588-uart7-m2\n"
            "extraargs=swiotlb=65536\n",
        )

    def test_first_run_then_nothing(self):
        steps = ("step_memory_cgroup", "step_console_mode", "step_boot_time")
        self.write("sys/fs/cgroup/cgroup.controllers", "cpuset cpu io pids\n")
        out, reboot = self.run_section(live=False, steps=steps)
        self.assertTrue(reboot, out)
        env_lines = dict(
            line.split("=", 1)
            for line in self.read("boot/armbianEnv.txt").splitlines()
            if "=" in line
        )
        self.assertEqual(env_lines["overlay_prefix"], "rockchip-rk3588")
        self.assertEqual(env_lines["overlays"].split(), ["rk3588-uart7-m2", "panthor-gpu"])
        self.assertEqual(
            env_lines["extraargs"].split(),
            ["swiotlb=65536", "cgroup_enable=memory", "video=HDMI-A-1:1920x1080@60", "cma=256M", "quiet"],
        )
        self.assertEqual(env_lines["verbosity"], "1")
        self.assertEqual(env_lines["console"], "serial")
        self.assertEqual(env_lines["bootlogo"], "false")
        self.assertEqual(env_lines["rootdev"], "UUID=11111111-2222-3333-4444-555555555555")
        # Second run with memory controller live: completely idempotent.
        self.write("sys/fs/cgroup/cgroup.controllers", "cpuset cpu io memory pids\n")
        before = {p: os.stat(p).st_mtime_ns for p in (self.ours, self.dropin, self.path("boot/armbianEnv.txt"))}
        out, reboot = self.run_section(live=True, steps=steps)
        self.assertFalse(reboot, out)
        self.assertEqual({p: os.stat(p).st_mtime_ns for p in before}, before)

    def test_the_image_gets_the_same(self):
        steps = ("step_memory_cgroup", "step_console_mode", "step_boot_time")
        self.run_section(live=False, steps=steps)
        made = {p: self.read(p) for p in ("etc/systemd/system/systemd-user-sessions.service",
                                           "etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf",
                                           "boot/armbianEnv.txt")}
        out, reboot = self.run_section(live=True, steps=steps)
        self.assertFalse(reboot, out)
        self.assertEqual({p: self.read(p) for p in made}, made)

    def test_pi5_all_boot_steps_and_custom_video_preserved(self):
        # Covered by SetupBoot on cmdline.txt; here verify custom HDMI mode in extraargs.
        self.write(
            "boot/armbianEnv.txt",
            "overlay_prefix=rockchip-rk3588\noverlays=panthor-gpu\nextraargs=video=HDMI-A-1:3840x2160@60\n",
        )
        steps = ("step_memory_cgroup", "step_console_mode", "step_boot_time")
        self.run_section(live=False, steps=steps)
        env_lines = dict(line.split("=", 1) for line in self.read("boot/armbianEnv.txt").splitlines() if "=" in line)
        extra = env_lines["extraargs"].split()
        self.assertIn("video=HDMI-A-1:3840x2160@60", extra)
        self.assertNotIn("video=HDMI-A-1:1920x1080@60", extra)
        self.assertEqual(extra.count("cgroup_enable=memory"), 1)
        self.assertEqual(extra.count("quiet"), 1)

    def test_overlay_prefix_repaired_when_panthor_dtbo_uses_rockchip_rk3588(self):
        self.write(
            "boot/armbianEnv.txt",
            "overlay_prefix=rockchip\nrootdev=UUID=x\n",
        )
        self.write("boot/dtb/rockchip/overlay/rockchip-rk3588-panthor-gpu.dtbo", "dtbo")
        out, reboot = self.run_section(live=False, steps=("step_console_mode",))
        self.assertTrue(reboot, out)
        env_lines = dict(line.split("=", 1) for line in self.read("boot/armbianEnv.txt").splitlines() if "=" in line)
        self.assertEqual(env_lines["overlay_prefix"], "rockchip-rk3588")
        self.assertEqual(env_lines["overlays"], "panthor-gpu")

    def test_rock5c_cma_sizing_and_idempotency(self):
        # 2 GB SKU -> cma=256M
        mem_2g = self.path("meminfo-2g")
        self.write("meminfo-2g", "MemTotal:        2048000 kB\n")
        self.write("boot/armbianEnv.txt", "overlay_prefix=rockchip-rk3588\noverlays=panthor-gpu\nextraargs=swiotlb=65536\n")
        out, reboot = self.run_section(live=True, steps=("step_console_mode",), env_extra={"CM_MEMINFO": mem_2g})
        self.assertTrue(reboot, out)
        extra = dict(l.split("=", 1) for l in self.read("boot/armbianEnv.txt").splitlines() if "=" in l)["extraargs"].split()
        self.assertEqual([w for w in extra if w.startswith("cma=")], ["cma=256M"])

        # Re-run on 4 GB+ meminfo with cma= already set -> strictly idempotent, no duplicate cma=.
        mem_4g = self.path("meminfo-4g")
        self.write("meminfo-4g", "MemTotal:        4096000 kB\n")
        before = self.read("boot/armbianEnv.txt")
        out, reboot = self.run_section(live=True, steps=("step_console_mode",), env_extra={"CM_MEMINFO": mem_4g})
        self.assertFalse(reboot, out)
        self.assertEqual(self.read("boot/armbianEnv.txt"), before)

        # Fresh 4 GB+ SKU -> cma=512M
        self.write("boot/armbianEnv.txt", "overlay_prefix=rockchip-rk3588\noverlays=panthor-gpu\nextraargs=swiotlb=65536\n")
        out, reboot = self.run_section(live=True, steps=("step_console_mode",), env_extra={"CM_MEMINFO": mem_4g})
        self.assertTrue(reboot, out)
        extra = dict(l.split("=", 1) for l in self.read("boot/armbianEnv.txt").splitlines() if "=" in l)["extraargs"].split()
        self.assertEqual([w for w in extra if w.startswith("cma=")], ["cma=512M"])

        # Image mode defaults to 256M regardless of build host RAM, and honors CM_ROCK5C_CMA override.
        self.write("boot/armbianEnv.txt", "overlay_prefix=rockchip-rk3588\noverlays=panthor-gpu\n")
        self.run_section(live=False, steps=("step_console_mode",), env_extra={"CM_MEMINFO": mem_4g})
        extra = dict(l.split("=", 1) for l in self.read("boot/armbianEnv.txt").splitlines() if "=" in l)["extraargs"].split()
        self.assertEqual([w for w in extra if w.startswith("cma=")], ["cma=256M"])

        self.write("boot/armbianEnv.txt", "overlay_prefix=rockchip-rk3588\noverlays=panthor-gpu\n")
        self.run_section(live=False, steps=("step_console_mode",), env_extra={"CM_ROCK5C_CMA": "512M"})
        extra = dict(l.split("=", 1) for l in self.read("boot/armbianEnv.txt").splitlines() if "=" in l)["extraargs"].split()
        self.assertEqual([w for w in extra if w.startswith("cma=")], ["cma=512M"])

        # Custom pre-existing cma=384M is preserved without duplicating.
        self.write("boot/armbianEnv.txt", "overlay_prefix=rockchip-rk3588\noverlays=panthor-gpu\nextraargs=video=HDMI-A-1:1920x1080@60 cma=384M\n")
        out, reboot = self.run_section(live=True, steps=("step_console_mode",), env_extra={"CM_MEMINFO": mem_4g})
        self.assertFalse(reboot, out)
        extra = dict(l.split("=", 1) for l in self.read("boot/armbianEnv.txt").splitlines() if "=" in l)["extraargs"].split()
        self.assertEqual([w for w in extra if w.startswith("cma=")], ["cma=384M"])


@unittest.skipUnless(bool(shutil.which("bash")), "needs bash")
class SetupBootExtlinux(SetupBoot):
    BOARD = "rock5c"

    def init_boot_files(self):
        self.write(
            "boot/extlinux/extlinux.conf",
            "label linux\n"
            "    kernel /Image\n"
            "    fdt /rk3588s-rock-5c.dtb\n"
            "    append root=UUID=abcd rw rootwait\n",
        )

    def test_first_run_then_nothing(self):
        steps = ("step_memory_cgroup", "step_console_mode", "step_boot_time")
        out, reboot = self.run_section(live=False, steps=steps)
        self.assertTrue(reboot, out)
        conf = self.read("boot/extlinux/extlinux.conf")
        append = [l.strip() for l in conf.splitlines() if l.strip().startswith("append ")][0].split()
        self.assertEqual(append.count("cgroup_enable=memory"), 1)
        self.assertEqual(append.count("video=HDMI-A-1:1920x1080@60"), 1)
        self.assertEqual(append.count("cma=256M"), 1)
        self.assertEqual(append.count("quiet"), 1)
        before = os.stat(self.path("boot/extlinux/extlinux.conf")).st_mtime_ns
        out, reboot = self.run_section(live=True, steps=steps)
        self.assertFalse(reboot, out)
        self.assertEqual(os.stat(self.path("boot/extlinux/extlinux.conf")).st_mtime_ns, before)

    def test_the_image_gets_the_same(self):
        steps = ("step_memory_cgroup", "step_console_mode", "step_boot_time")
        self.run_section(live=False, steps=steps)
        made = self.read("boot/extlinux/extlinux.conf")
        out, reboot = self.run_section(live=True, steps=steps)
        self.assertFalse(reboot, out)
        self.assertEqual(self.read("boot/extlinux/extlinux.conf"), made)

    def test_pi5_all_boot_steps_and_custom_video_preserved(self):
        self.write(
            "boot/extlinux/extlinux.conf",
            "label linux\n    APPEND root=UUID=abcd video=HDMI-A-1:1280x720@60\n",
        )
        self.run_section(live=False, steps=("step_console_mode", "step_boot_time"))
        conf = self.read("boot/extlinux/extlinux.conf")
        self.assertIn("video=HDMI-A-1:1280x720@60", conf)
        self.assertNotIn("video=HDMI-A-1:1920x1080@60", conf)
        self.assertIn("quiet", conf)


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
