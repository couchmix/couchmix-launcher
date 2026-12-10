#!/usr/bin/env python3
"""The Wi-Fi country's root helper in a container, as root
inside the couchmix-wifi-country-test image (Dockerfile here has how to run it):

  - system/root/install.sh puts the helper, its unit and the polkit rule
    in place, owned and moded as they should be, and again changes nothing;
  - the helper by hand: a country's persistence (cmdline.txt as
    raspi-config leaves it, systemd-rfkill's saved Wi-Fi state, iw reg set,
    the unblock, NetworkManager's state when it isn't running), world, and
    everything it refuses;
  - through systemd and polkit as the console's user (couch), in its
    sandbox, and what polkit refuses: other verbs, other units, other
    instances, other users;
  - couchmix-system's side (wificountry.py) against all of it, as couch:
    the Pi's recorded scan (US, announced), and none announced then
    picked.

iw, rfkill and nmcli are stand-ins (fake-*) that log to the journal.
"""

import json
import os
import shutil
import subprocess
import sys
import unittest

SYS = "/system"
HERE = os.path.join(SYS, "sim", "wificountry")
IW_DIR = os.path.join(SYS, "tests", "iw")
CMDLINE = "/boot/firmware/cmdline.txt"
ARMBIAN_ENV = "/boot/armbianEnv.txt"
FRESH = ("console=serial0,115200 console=tty1 root=PARTUUID=8b185d7a-02 rootfstype=ext4 fsck.repair=yes rootwait "
         "cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet\n")
RFK = "/var/lib/systemd/rfkill"
WLAN = os.path.join(RFK, "platform-1001100000.mmc:wlan")
BT = os.path.join(RFK, "platform-107d50c000.serial:bluetooth")
NM_STATE = "/var/lib/NetworkManager/NetworkManager.state"
NM_STATE_TEXT = "[main]\nNetworkingEnabled=true\nWirelessEnabled=false\nWWANEnabled=true\n"
HELPER = "/usr/local/libexec/couchmix-wifi-country"
UNIT = "/etc/systemd/system/couchmix-wifi-country@.service"
RULE = "/etc/polkit-1/rules.d/50-couchmix-wifi-country.rules"


def sh(*args, user=None, env=None):
    if user:
        args = ("runuser", "-u", user, "--") + args
    return subprocess.run(args, capture_output=True, text=True, env=env)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


class Helper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sh("systemctl", "is-system-running", "--wait")  # degraded is fine: up is what counts
        for name, dest in (("fake-iw", "/usr/sbin/iw"), ("fake-rfkill", "/usr/sbin/rfkill"),
                           ("fake-nmcli", "/usr/bin/nmcli")):
            shutil.copy(os.path.join(HERE, name), dest)
            os.chmod(dest, 0o755)
        # NetworkManager stands in as a unit that only runs, so systemctl
        # is-active says what the test wants.
        write("/etc/systemd/system/NetworkManager.service",
              "[Service]\nExecStart=/bin/sleep infinity\n")
        sh("systemctl", "daemon-reload")
        for path in (HELPER, UNIT, RULE):  # from an earlier run in the same container
            if os.path.exists(path):
                os.remove(path)
        cls.install = sh("sh", os.path.join(SYS, "root", "install.sh"), "couch")

    def setUp(self):
        write("/etc/couchmix/device.json", read(SYS + "/couchmix_system/profiles/pi5.json"))
        write(CMDLINE, FRESH)
        write(WLAN, "1\n")
        write(BT, "1\n")
        write(NM_STATE, NM_STATE_TEXT)
        write("/etc/fake-iw/reg", "00\n")
        for f in ("/etc/fake-iw/dump", ARMBIAN_ENV):
            if os.path.exists(f):
                os.remove(f)
        sh("systemctl", "stop", "NetworkManager.service")
        for u in sh("systemctl", "list-units", "--all", "--plain", "--no-legend",
                    "couchmix-wifi-country@*").stdout.split("\n"):
            if u.split():
                sh("systemctl", "reset-failed", u.split()[0])
        self.cursor = self.journal_cursor()

    @staticmethod
    def journal_cursor():
        out = sh("journalctl", "-n", "0", "--show-cursor", "-q").stdout
        return next((ln.split("cursor: ", 1)[1] for ln in out.splitlines() if "cursor: " in ln), None)

    def logged(self, tag):
        sh("journalctl", "--sync")
        args = ["journalctl", "-t", tag, "-o", "cat", "-q"]
        if self.cursor:
            args.append(f"--after-cursor={self.cursor}")
        return [ln for ln in sh(*args).stdout.splitlines() if ln]

    def helper(self, *args):
        r = sh(HELPER, *args)
        return r.returncode, json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else None

    # ── install.sh ──
    def test_install(self):
        self.assertEqual(self.install.returncode, 0, self.install.stderr)
        self.assertEqual(sorted(self.install.stdout.split()), sorted(["installed", HELPER, "installed", UNIT,
                                                                      "installed", RULE]))
        stat = {p: sh("stat", "-c", "%U:%G %a", p).stdout.strip() for p in (HELPER, UNIT, RULE)}
        self.assertEqual(stat, {HELPER: "root:root 755", UNIT: "root:root 644", RULE: "root:polkitd 640"})
        self.assertIn('subject.user == "couch"', read(RULE))
        self.assertNotIn("@USER@", read(RULE))
        again = sh("sh", os.path.join(SYS, "root", "install.sh"), "couch")
        self.assertEqual((again.returncode, again.stdout), (0, ""), "nothing to change")
        for bad in ("nobody-here", 'couch"; //', "Couch", ""):
            r = sh("sh", os.path.join(SYS, "root", "install.sh"), bad)
            self.assertNotEqual(r.returncode, 0, bad)
        self.assertIn('subject.user == "couch"', read(RULE), "untouched by the refusals")

    # ── by hand ──
    def test_a_country(self):
        rc, out = self.helper("US")
        self.assertEqual((rc, out["ok"], out["failed"]), (0, True, []))
        self.assertEqual(read(CMDLINE), FRESH[:-1] + " cfg80211.ieee80211_regdom=US\n",
                         "raspi-config's sed: appended to the line")
        self.assertEqual(read(WLAN), "0\n", "systemd-rfkill unblocks it at boot")
        self.assertEqual(read(BT), "1\n", "only the Wi-Fi's")
        self.assertIn("WirelessEnabled=true", read(NM_STATE), "NetworkManager not running: its state file")
        self.assertEqual(self.logged("fake-iw"), ["reg set US"])
        self.assertEqual(self.logged("fake-rfkill"), ["unblock wifi"])
        self.assertEqual(self.logged("fake-nmcli"), [])
        self.assertFalse([f for f in os.listdir("/boot/firmware") if f != "cmdline.txt"], "no file left beside it")

    def test_another_country_replaces_it(self):
        write(CMDLINE, "console=tty1 cfg80211.ieee80211_regdom=GB root=/dev/x  quiet\n")
        self.assertEqual(self.helper("FR")[0], 0)
        self.assertEqual(read(CMDLINE), "console=tty1 root=/dev/x  quiet cfg80211.ieee80211_regdom=FR\n")
        self.assertEqual(self.helper("FR")[0], 0)
        self.assertEqual(read(CMDLINE).count("regdom"), 1, "the same again changes nothing")
        write(CMDLINE, "console=tty1 quiet")  # no newline: none added
        self.helper("DE")
        self.assertEqual(read(CMDLINE), "console=tty1 quiet cfg80211.ieee80211_regdom=DE")

    def test_networkmanager_running(self):
        """raspi-config's way with NetworkManager: nmcli radio wifi on."""
        sh("systemctl", "start", "NetworkManager.service")
        self.assertEqual(self.helper("NL")[0], 0)
        self.assertEqual(self.logged("fake-nmcli"), ["root: radio wifi on"])
        self.assertEqual(read(NM_STATE), NM_STATE_TEXT, "NetworkManager keeps its own state")

    def test_what_it_refuses(self):
        iso = {ln.split("\t")[0] for ln in read("/usr/share/zoneinfo/iso3166.tab").splitlines()
               if ln and not ln.startswith("#")}
        db = read_regdb()
        no_regdb = sorted(iso - db)[0]  # a country the kernel couldn't set
        for arg in ("us", "ZZ", "XX", "AN", no_regdb, "U S", "../US", "", "00", "WORLD", "world ", "USA"):
            rc, _ = self.helper(arg)
            self.assertEqual(rc, 2, repr(arg))
        rc, _ = self.helper("US", "GB")
        self.assertEqual(rc, 2, "one argument")
        self.assertEqual(read(CMDLINE), FRESH)
        self.assertEqual(read(WLAN), "1\n")
        self.assertEqual(self.logged("fake-iw"), [])

    def test_world(self):
        rc, out = self.helper("world")
        self.assertEqual((rc, out["did"]), (0, ["iw reg set 00", "rfkill unblock wifi", "NetworkManager.state"]))
        self.assertEqual(read(CMDLINE), FRESH, "nothing that lasts")
        self.assertEqual(read(WLAN), "1\n")
        # A country on cmdline.txt (the dev Pi's), or in the kernel: refused.
        write(CMDLINE, FRESH[:-1] + " cfg80211.ieee80211_regdom=US\n")
        self.assertEqual(self.helper("world")[0], 3)
        write(CMDLINE, FRESH)
        write("/etc/fake-iw/reg", "GB\n")
        rc, out = self.helper("world")
        self.assertEqual(rc, 3)
        self.assertIn("GB", out["refused"])
        self.assertEqual([x for x in self.logged("fake-iw") if x.startswith("reg set")], ["reg set 00"])

    # ── through polkit, as the console's user ──
    def start(self, unit, user="couch", verb="start"):
        return sh("systemctl", "--no-ask-password", verb, unit, user=user)

    def test_as_the_console_user(self):
        sh("systemctl", "start", "NetworkManager.service")
        r = self.start("couchmix-wifi-country@DE.service")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(CMDLINE), FRESH[:-1] + " cfg80211.ieee80211_regdom=DE\n", "in its sandbox, it writes")
        self.assertEqual(read(WLAN), "0\n")
        self.assertEqual(self.logged("fake-nmcli"), ["root: radio wifi on"])
        out = sh("journalctl", "-u", "couchmix-wifi-country@DE.service", "-o", "cat", "-q").stdout
        self.assertIn('"ok": true', out)
        r = self.start("couchmix-wifi-country@world.service")
        self.assertNotEqual(r.returncode, 0, "world, with a country set: the helper refuses, the unit fails")
        self.assertIn("failed", r.stderr)
        self.assertEqual(read(CMDLINE), FRESH[:-1] + " cfg80211.ieee80211_regdom=DE\n")

    def test_armbian_env_in_the_sandbox(self):
        write("/etc/couchmix/device.json", read(SYS + "/couchmix_system/profiles/rock5c.json"))
        # A leftover Pi boot file must not select the wrong backend.
        write(ARMBIAN_ENV, "verbosity=1\nextraargs=cgroup_enable=memory quiet\n")
        r = self.start("couchmix-wifi-country@DE.service")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(ARMBIAN_ENV),
                         "verbosity=1\nextraargs=cgroup_enable=memory quiet cfg80211.ieee80211_regdom=DE\n")
        r = self.start("couchmix-wifi-country@world.service")
        self.assertNotEqual(r.returncode, 0)

    def test_what_polkit_refuses(self):
        for unit, user, verb in (("couchmix-wifi-country@DE.service", "other", "start"),
                                 ("couchmix-wifi-country@DE.service", "couch", "restart"),
                                 ("couchmix-wifi-country@DE.service", "couch", "stop"),
                                 ("couchmix-wifi-country@de.service", "couch", "start"),
                                 ("couchmix-wifi-country@DEU.service", "couch", "start"),
                                 ("couchmix-wifi-country@D\\x2dE.service", "couch", "start"),
                                 ("NetworkManager.service", "couch", "start"),
                                 ("systemd-tmpfiles-clean.service", "couch", "start")):
            r = self.start(unit, user, verb)
            self.assertNotEqual(r.returncode, 0, (unit, user, verb))
            self.assertRegex(r.stderr, "Access denied|authentication required", (unit, user, verb))
        self.assertEqual(sh("systemctl", "is-active", "NetworkManager.service").stdout.strip(), "inactive")
        # polkit lets ZZ through (two capitals); the helper doesn't.
        r = self.start("couchmix-wifi-country@ZZ.service")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotRegex(r.stderr, "Access denied|authentication required")
        self.assertEqual(read(CMDLINE), FRESH)

    def test_the_sandbox(self):
        r = sh("systemd-analyze", "security", "--no-pager", "couchmix-wifi-country@US.service")
        score = next((ln for ln in r.stdout.splitlines() if "Overall exposure" in ln), r.stdout[-300:])
        print(f"\n  {score.strip()}", file=sys.stderr)
        show = sh("systemctl", "show", "couchmix-wifi-country@US.service", "-p", "ProtectSystem",
                  "-p", "CapabilityBoundingSet", "-p", "NoNewPrivileges").stdout
        self.assertIn("ProtectSystem=strict", show)
        self.assertIn("CapabilityBoundingSet=cap_net_admin", show)
        self.assertIn("NoNewPrivileges=yes", show)

    # ── couchmix-system's side, as the console's user ──
    def couchmix_system(self, then=""):
        code = f"""
import json, subprocess, sys
sys.path.insert(0, "/system")
from couchmix_system import wificountry as wc
log = []
nm = lambda *a: subprocess.run(["nmcli", *a], capture_output=True)
c = wc.WifiCountry(subprocess.run, lambda kind, **f: log.append(kind), nm=nm, iw="/usr/sbin/iw",
                   boot_cmdline="{CMDLINE}", scan_wait=0.1)
c.running = True
c.do_start()
first = c.wire()
{then}
print(json.dumps({{"first": first, "last": c.wire(), "countries": len(c.list()), "top": c.list()[:2],
                  "gb": dict(c.list()).get("GB"), "log": log}}))
"""
        r = sh("python3", "-I", "-c", code, user="couch")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_couchmix_system_announced(self):
        write("/etc/fake-iw/dump", os.path.join(IW_DIR, "pi5-scan-dump.txt") + "\n")
        got = self.couchmix_system()
        st = got["first"]
        self.assertEqual((st["state"], st["country"], st["how"], st["error"]), ("set", "US", "announced", None),
                         got["log"])
        self.assertEqual(st["announced"], {"US": {"aps": 2, "best": -55.0}})  # routers: the recorded scan's two
        self.assertEqual(read(CMDLINE), FRESH[:-1] + " cfg80211.ieee80211_regdom=US\n")
        self.assertIn("couch: dev wifi rescan ifname wlan0", self.logged("fake-nmcli"))
        units = sh("journalctl", "-o", "cat", "-q", f"--after-cursor={self.cursor}", "-u",
                   "couchmix-wifi-country@world.service", "-u", "couchmix-wifi-country@US.service").stdout
        self.assertIn('"arg": "world"', units)
        self.assertIn('"arg": "US"', units)
        self.assertGreater(got["countries"], 150, "trixie's tzdata and regulatory database")
        self.assertEqual(got["top"][0], ["US", "United States"])
        self.assertEqual(got["gb"], "United Kingdom")

    def test_couchmix_system_none_announced(self):
        none = "/tmp/none-announced.txt"
        write(none, "".join(ln for ln in read(os.path.join(IW_DIR, "pi5-scan-dump.txt")).splitlines(True)
                            if not ln.startswith("\tCountry:") and not ln.startswith("\t\tChannels")))
        os.chmod(none, 0o644)
        write("/etc/fake-iw/dump", none + "\n")
        got = self.couchmix_system(then="""
ok = c.pick("NL")
while not c.jobs.empty():
    kind, kw = c.jobs.get()
    getattr(c, "do_" + kind)(**kw)
""")
        self.assertEqual((got["first"]["state"], got["first"]["aps"]), ("pick", 8))
        st = got["last"]
        self.assertEqual((st["state"], st["country"], st["how"]), ("set", "NL", "picked"), got["log"])
        self.assertEqual(read(CMDLINE), FRESH[:-1] + " cfg80211.ieee80211_regdom=NL\n")


def read_regdb():
    with open("/lib/firmware/regulatory.db", "rb") as f:
        db = f.read()
    out, o = set(), 8
    while db[o:o + 2] != b"\0\0":
        out.add(db[o:o + 2].decode())
        o += 4
    return out


if __name__ == "__main__":
    unittest.main(verbosity=2)
