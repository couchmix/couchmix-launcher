#!/usr/bin/env python3
"""Wi-Fi: couchmix_system/network.py against NetworkManager,
faked two ways, with the same tests:

  - Fake: the sim's pretend nmcli (system/sim/fake_nmcli.py), in process.
    Standard library only, so it runs anywhere.
  - Dbusmock: the real nmcli against python-dbusmock's NetworkManager
    template (nm_mock.py makes it join and fail as NetworkManager does).
    That checks what network.py reads and runs against nmcli itself, and
    so that the pretend one answers as it does. In Docker, from the repo
    root:

      docker build -t couchmix-nm-test system/sim/nm
      docker run --rm -v "$PWD/system":/system:ro -w /system couchmix-nm-test \\
        python3 -m unittest tests.test_network

Covered: what's read (the network in use, its signal, nearby networks one
per name, strongest first, saved ones, Ethernet only when plugged in);
joining a new network; a wrong password, a network out of range and one
with no internet, each falling back to the network that was in use; the
network in use joined again with a wrong password (the hands-on case);
forgetting; a trial connection left by a crash; and that no password is
ever logged. And: a NetworkManager with no
connectivity check (the Pi's), which says full for any network, so a probe
of our own decides; a check that never answers; and NetworkManager's own
autoconnect of the old network waited for, not started over.

And what was found hands-on: the old network's access point
refusing the console for a while after a wrong password, NetworkManager
giving up on it meanwhile, and nmcli's wait running out while
NetworkManager is still at it. The way back follows NetworkManager until
it's back, never says it failed meanwhile, never starts NetworkManager's
attempt over, and lets another join or forget take over.
"""

import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "sim"))
sys.path.insert(0, HERE)

from couchmix_system import network  # noqa: E402
from couchmix_system.network import Network, Nmcli, classify, kind_of, password_ok, split  # noqa: E402
import fake_nmcli  # noqa: E402

try:
    import dbus
    import dbusmock
    import nm_mock
except ImportError:
    dbusmock = None

HOME, UP, NEIGH, CAFE, PRINTER, GARAGE = ("Couchmix Home", "Upstairs", "Neighbours 5G", "Cafe Guest",
                                          "Printer-7F3A", "Garage")
HOME_PW, UP_PW, PRINTER_PW = "living room", "up the stairs", "printer123"
HOME_UUID = "d3282e97-a39d-3695-b00b-256b8f0ce711"


def world(**changes):
    w = copy.deepcopy(fake_nmcli.WORLD)
    w["join_s"] = 0
    w.update(changes)
    return w


class Pure(unittest.TestCase):
    def test_terse_lines(self):
        self.assertEqual(split(r"*:My\:Net:70:WPA2"), ["*", "My:Net", "70", "WPA2"])
        self.assertEqual(split(r"a\\b:"), ["a\\b", ""])

    def test_security_kinds(self):
        self.assertEqual([kind_of(s) for s in ("", "--", "WPA2", "WPA1 WPA2", "WPA2 WPA3", "WPA3", "WEP",
                                               "WPA2 802.1X")],
                         ["open", "open", "psk", "psk", "psk", "sae", "unsupported", "unsupported"])

    def test_passwords(self):
        self.assertTrue(password_ok("12345678"))
        self.assertTrue(password_ok("a" * 63))
        self.assertTrue(password_ok("0123456789abcdef" * 4))
        for bad in ("1234567", "a" * 65, "g" * 64, "café ole", "tab\there", None, 12345678):
            self.assertFalse(password_ok(bad), bad)

    def test_why_it_failed(self):
        no_secrets = "Error: Connection activation failed: (7) Secrets were required, but not provided."
        self.assertEqual(classify(4, no_secrets), "wrong_password")
        self.assertEqual(classify(10, "Error: No network with SSID 'x' found."), "out_of_range")
        self.assertEqual(classify(4, "Error: Connection activation failed: (53) The Wi-Fi network could not be "
                                     "found."), "out_of_range")
        self.assertEqual(classify(3, "Error: Timeout expired (45 seconds)"), "out_of_range")
        self.assertEqual(classify(4, "Error: Connection activation failed: (5) IP configuration could not be "
                                     "reserved"), "no_internet")
        self.assertEqual(classify(4, "Error: something else"), "failed")
        # Real wrong password: 4-way handshake fails -> config -> need-auth (SUPPLICANT_DISCONNECT=8).
        wrong_pw_states = [(40, 30, 0), (50, 40, 0), (60, 50, 0), (40, 60, 0), (50, 40, 0), (60, 50, 8), (120, 60, 7)]
        self.assertEqual(classify(4, no_secrets, states=wrong_pw_states, has_psk=True), "wrong_password")
        self.assertEqual(classify(4, no_secrets, states=wrong_pw_states, has_psk=False), "wrong_password")
        # Weak signal / AP association reject timeout: association took too long -> config -> need-auth (NONE=0).
        assoc_timeout_states = [
            (110, 100, 60), (30, 110, 60),  # old connection disconnecting
            (40, 30, 0), (50, 40, 0), (60, 50, 0), (40, 60, 0), (50, 40, 0), (60, 50, 0), (120, 60, 7),
            (30, 120, 0), (40, 30, 0), (50, 40, 0), (60, 50, 8), (120, 60, 7),  # subsequent autoconnect ignored
        ]
        self.assertEqual(classify(4, no_secrets, states=assoc_timeout_states, has_psk=True), "timed_out")
        self.assertEqual(classify(4, no_secrets, states=assoc_timeout_states, has_psk=False), "timed_out")
        # Saved profile genuinely missing stored secrets: fails straight after initial config -> need-auth (NONE=0).
        missing_secret_states = [(40, 30, 0), (50, 40, 0), (60, 50, 0), (120, 60, 7)]
        self.assertEqual(classify(4, no_secrets, states=missing_secret_states, has_psk=False), "wrong_password")

    def test_parse_state_changes(self):
        sample = "\n".join([
            "signal time=1.0 sender=org.freedesktop.DBus -> destination=:1.9 serial=2 "
            "path=/org/freedesktop/DBus; interface=org.freedesktop.DBus; member=NameAcquired",
            '   string ":1.9"',
            "signal time=2.0 sender=:1.5 -> destination=(null destination) serial=10 "
            "path=/org/freedesktop/NetworkManager/Devices/3; "
            "interface=org.freedesktop.NetworkManager.Device; member=StateChanged",
            "   uint32 60",
            "   uint32 50",
            "   uint32 0",
            "signal time=2.1 sender=:1.5 -> destination=(null destination) serial=11 "
            "path=/org/freedesktop/NetworkManager/Devices/9; "
            "interface=org.freedesktop.NetworkManager.Device; member=StateChanged",
            "   uint32 60",
            "   uint32 50",
            "   uint32 8",
            "signal time=2.2 sender=:1.5 -> destination=(null destination) serial=12 "
            "path=/org/freedesktop/NetworkManager/Devices/3; "
            "interface=org.freedesktop.NetworkManager.Device; member=StateChanged",
            "   uint32 120",
            "   uint32 60",
            "   uint32 7",
        ])
        self.assertEqual(
            network.parse_state_changes(sample, path="/org/freedesktop/NetworkManager/Devices/3"),
            [(60, 50, 0), (120, 60, 7)],
        )

    def test_state_watch_subprocess_captures_assoc_timeout(self):
        """_StateWatch runs dbus-monitor around con up, parses StateChanged for
        the Wi-Fi device path, and terminates the child cleanly."""
        import tempfile
        tmp = tempfile.mkdtemp(prefix="couchmix-statewatch-")
        self.addCleanup(shutil.rmtree, tmp, True)
        fake_nmcli = os.path.join(tmp, "nmcli")
        fake_mon = os.path.join(tmp, "dbus-monitor")
        with open(fake_nmcli, "w") as f:
            f.write("#!/bin/sh\necho /org/freedesktop/NetworkManager/Devices/3\n")
        os.chmod(fake_nmcli, 0o755)
        with open(fake_mon, "w") as f:
            f.write(
                "#!/usr/bin/env python3\n"
                "import signal, sys, time\n"
                "signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\n"
                "p = '/org/freedesktop/NetworkManager/Devices/3'\n"
                "print('signal time=1.0 sender=org.freedesktop.DBus -> destination=:1.1 serial=1 "
                "path=/org/freedesktop/DBus; interface=org.freedesktop.DBus; member=NameAcquired', flush=True)\n"
                "print('   string \":1.1\"', flush=True)\n"
                "for new, old, reason in [(40,30,0),(50,40,0),(60,50,0),(40,60,0),(50,40,0),(60,50,0),(120,60,7)]:\n"
                "    print(f'signal time=2.0 sender=:1.5 -> destination=(null destination) serial=2 path={p}; "
                "interface=org.freedesktop.NetworkManager.Device; member=StateChanged', flush=True)\n"
                "    print(f'   uint32 {new}', flush=True)\n"
                "    print(f'   uint32 {old}', flush=True)\n"
                "    print(f'   uint32 {reason}', flush=True)\n"
                "while True:\n"
                "    time.sleep(1)\n"
            )
        os.chmod(fake_mon, 0o755)
        nm = Nmcli(path=fake_nmcli, dbus_monitor=fake_mon)
        with nm.watch_states("wlan0") as watch:
            states = watch.stop(wait_failed=True)
        self.assertEqual(states[-2:], [(60, 50, 0), (120, 60, 7)])
        self.assertEqual(
            classify(4, "Error: Connection activation failed: (7) Secrets were required, but not provided.",
                     states=states, has_psk=True),
            "timed_out",
        )

    def test_addresses(self):
        # `ip -o addr show` on a console on Wi-Fi with IPv6, and a stale
        # address or two: IPv4 first, then global and unique local IPv6.
        text = "\n".join([
            "1: lo    inet 127.0.0.1/8 scope host lo\\       valid_lft forever preferred_lft forever",
            "1: lo    inet6 ::1/128 scope host noprefixroute \\       valid_lft forever preferred_lft forever",
            "3: wlan0    inet6 2a02:8071:5180::23/64 scope global dynamic mngtmpaddr noprefixroute \\"
            "       valid_lft 86000sec preferred_lft 14000sec",
            "3: wlan0    inet6 2a02:8071:5180::9f3e/64 scope global temporary dynamic \\"
            "       valid_lft 86000sec preferred_lft 14000sec",
            "3: wlan0    inet6 fd64:cfe8:d039:46d6::23/64 scope global dynamic noprefixroute \\"
            "       valid_lft 1658sec preferred_lft 1658sec",
            "3: wlan0    inet6 2a02:8071:5181::23/64 scope global deprecated dynamic \\"
            "       valid_lft 600sec preferred_lft 0sec",
            "3: wlan0    inet6 fe80::becf:7ff2:a431:91d8/64 scope link noprefixroute \\"
            "       valid_lft forever preferred_lft forever",
            "3: wlan0    inet 192.168.1.23/24 brd 192.168.1.255 scope global dynamic noprefixroute wlan0\\"
            "       valid_lft 83056sec preferred_lft 83056sec",
            "2: eth0    inet 169.254.7.1/16 brd 169.254.255.255 scope link eth0\\       valid_lft forever",
            "4: eth1    inet 10.0.0.5/8 scope global eth1\\       valid_lft forever preferred_lft forever",
            "4: eth1    inet 10.0.0.5/8 scope global secondary eth1\\       valid_lft forever",
            "garbage", ""])
        self.assertEqual(network.parse_addresses(text), ["192.168.1.23", "10.0.0.5", "2a02:8071:5180::23",
                                                         "fd64:cfe8:d039:46d6::23"])

        def run(rc, out):
            return lambda args, **kw: subprocess.CompletedProcess(args, rc, out, "")
        self.assertEqual(network.addresses(run(0, text))[0], "192.168.1.23")
        self.assertEqual(network.addresses(run(1, text)), [], "ip failed")

        def missing(args, **kw):
            raise FileNotFoundError(args[0])
        self.assertEqual(network.addresses(missing), [])


class CheckAvailable(unittest.TestCase):
    """Nmcli.check_available reads dbus-send's answer, as the Pi gives it."""

    def nmcli(self, rc, out):
        return Nmcli("nmcli", run=lambda argv, **kw: subprocess.CompletedProcess(argv, rc, out, ""))

    def test_the_pis_answer(self):
        pi = ("method return time=1791319791.768421 sender=:1.10 -> destination=:1.104122 serial=16821 "
              "reply_serial=2\n   variant       boolean {}\n")
        self.assertIs(self.nmcli(0, pi.format("false")).check_available(), False)
        self.assertIs(self.nmcli(0, pi.format("true")).check_available(), True)
        self.assertIsNone(self.nmcli(1, "").check_available(), "NetworkManager isn't there")
        self.assertIsNone(self.nmcli(0, "garbage").check_available())

        def missing(argv, **kw):
            raise FileNotFoundError(argv[0])
        self.assertIsNone(Nmcli("nmcli", run=missing).check_available())


class NetworkTests:
    """The tests, for either NetworkManager (setUp makes self.nm)."""

    def make(self, w):
        raise NotImplementedError

    def start(self, w=None):
        old = network.CHECK_S
        network.CHECK_S = 1.5  # NetworkManager's check, given less time than for real
        self.addCleanup(setattr, network, "CHECK_S", old)
        self.logged = []
        self.w = w or world()
        self.make(self.w)
        self.net = Network(self.nm, self.log, scan_wait=0, probe=self.truth, back_file=getattr(self, "back_file", None))
        self.net.start()
        self.addCleanup(self.net.stop)
        self.wait(lambda: self.net.st["available"] is not None and self.jobs_idle())
        return self.net

    def log(self, kind, **fields):
        self.logged.append({"kind": kind, **fields})

    def jobs_idle(self):
        return self.net.jobs.empty()

    def wait(self, pred, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            v = pred()
            if v:
                return v
            time.sleep(0.02)
        self.fail("timed out")

    def done(self, n, timeout=30.0):
        def ready():
            j = self.net.wire()["job"]
            return j if j and j["n"] == n and j["state"] == "done" else None
        j = self.wait(ready, timeout)
        self.wait(self.jobs_idle)
        return j

    def settled(self):
        """Read once more, and wait for it."""
        self.net.refresh()
        time.sleep(0.05)
        self.wait(self.jobs_idle)
        time.sleep(0.05)
        return self.net.wire()

    def truth(self):
        """The probe of the internet: what the network up reaches, by the
        world (nmcli says which network that is)."""
        rows, _ = self.nm.rows("-t", "-f", "UUID,TYPE,STATE", "con", "show", "--active")
        for r in rows or []:
            if len(r) >= 3 and r[1] == "802-11-wireless" and r[2] == "activated":
                ssid = self.nm("-t", "-g", "802-11-wireless.ssid", "con", "show", "uuid", r[0])[1].strip()
                a = next((a for a in self.w["aps"] if a["ssid"] == ssid), {})
                return "full" if a.get("internet") else "portal" if a.get("portal") else "limited"
        return "none"

    def names(self):
        return sorted(r[0] for r in self.nm.rows("-t", "-f", "NAME,TYPE", "con", "show")[0]
                      if r[1] == "802-11-wireless")

    def test_what_it_reads(self):
        net = self.start()
        st = net.wire()
        self.assertTrue(st["available"])
        w = st["wifi"]
        self.assertEqual((w["device"], w["ssid"], w["connected"]), ("wlan0", HOME, True))
        self.assertEqual(w["signal"], 78)
        self.assertEqual(st["connectivity"], "full")
        self.assertIsNone(st["ethernet"], "unplugged: not shown")
        nets = st["networks"]
        self.assertEqual([n["ssid"] for n in nets], [HOME, UP, NEIGH, CAFE, PRINTER, GARAGE], "strongest first")
        home = nets[0]
        self.assertEqual((home["in_use"], home["saved"], home["secure"], home["kind"]), (True, True, True, "psk"))
        cafe = next(n for n in nets if n["ssid"] == CAFE)
        self.assertEqual((cafe["secure"], cafe["kind"], cafe["saved"]), (False, "open", False))
        self.assertEqual(next(n for n in nets if n["ssid"] == GARAGE)["kind"], "unsupported")
        self.assertEqual(st["saved"], [HOME])
        self.assertIsNone(st["job"])

    def test_joining_a_new_network(self):
        net = self.start()
        n, err = net.join(UP, UP_PW)
        self.assertIsNone(err)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"]), ("joined", None))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["wifi"]["connected"], st["connectivity"]), (UP, True, "full"))
        self.assertEqual(st["saved"], sorted([HOME, UP]))
        # Named as the network, used again after a reboot; the one that was
        # in use is left as it was.
        self.assertEqual(self.names(), sorted(["netplan-wlan0-" + HOME, UP]))
        auto = {r[0]: r[1] for r in self.nm.rows("-t", "-f", "NAME,AUTOCONNECT", "con", "show")[0]}
        self.assertEqual((auto[UP], auto["netplan-wlan0-" + HOME]), ("yes", "yes"))
        rec = next(r for r in self.logged if r["kind"] == "network_join")
        self.assertEqual((rec["ssid"], rec["ok"], rec["new"], rec["old"]), (UP, True, True, HOME))

    def test_a_wrong_password_falls_back(self):
        net = self.start()
        n, _ = net.join(UP, "not the password")
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "wrong_password", HOME))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["wifi"]["connected"]), (HOME, True))
        self.assertEqual(self.names(), ["netplan-wlan0-" + HOME], "the trial connection is gone")
        self.assertEqual(st["saved"], [HOME])

    def test_the_network_in_use_with_a_wrong_password(self):
        """The hands-on case: the same network, its password typed wrong.
        Its own connection is never touched, and it's back on it."""
        net = self.start()
        n, _ = net.join(HOME, "wrong wrong")
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "wrong_password", HOME))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["wifi"]["uuid"]), (HOME, HOME_UUID))
        self.assertEqual(self.names(), ["netplan-wlan0-" + HOME])

    def test_the_network_in_use_with_its_password(self):
        net = self.start()
        n, _ = net.join(HOME, HOME_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"]), ("joined", None))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["connectivity"]), (HOME, "full"))
        self.assertNotEqual(st["wifi"]["uuid"], HOME_UUID, "its new connection is the one up")
        self.assertEqual(self.names(), [HOME], "superseded profile for the same SSID is removed")

    def test_joining_with_working_password_replaces_broken_preseed_profile(self):
        """A stale broken profile for the same SSID (e.g. mistyped preseed
        named 'Upstairs') is replaced once a new password succeeds, instead of
        creating 'Upstairs 2' alongside an autoconnect broken profile."""
        broken_uuid = "eeeeeeee-1111-2222-3333-444444444444"
        w = world(active={"wlan0": None, "eth0": None})
        self.also_saved(w, UP, broken_uuid, psk="wrong preseed", name=UP)
        net = self.start(w)
        n, _ = net.join(UP, UP_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"]), ("joined", None))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["connectivity"]), (UP, "full"))
        self.assertNotEqual(st["wifi"]["uuid"], broken_uuid)
        self.assertEqual(self.names(), sorted(["netplan-wlan0-" + HOME, UP]),
                         "broken same-SSID profile removed, other SSIDs untouched, no 'Upstairs 2'")

    def test_out_of_range(self):
        w = world()
        w["aps"] = [a for a in w["aps"] if a["ssid"] != UP]
        net = self.start(w)
        n, _ = net.join(UP, UP_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "out_of_range", HOME))
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)

    def test_no_internet_goes_back_to_the_network_that_had_it(self):
        net = self.start()
        n, _ = net.join(PRINTER, PRINTER_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "no_internet", HOME))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["connectivity"]), (HOME, "full"))
        self.assertEqual(st["saved"], [HOME])

    def test_no_internet_is_kept_with_nothing_before_it(self):
        net = self.start(world(active={"wlan0": None, "eth0": None}))
        self.assertFalse(net.wire()["wifi"]["connected"])
        n, _ = net.join(PRINTER, PRINTER_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"]), ("joined", "no_internet"), "no worse off than before")
        self.assertEqual(self.settled()["wifi"]["ssid"], PRINTER)

    def test_open_saved_and_unsupported_networks(self):
        net = self.start(world(active={"wlan0": None, "eth0": None}))
        n, _ = net.join(UP)
        self.assertEqual(self.done(n)["error"], "needs_password")
        n, _ = net.join(GARAGE, "12345678")
        self.assertEqual(self.done(n)["error"], "unsupported")
        n, _ = net.join(HOME)  # saved: its own password
        self.assertEqual(self.done(n)["result"], "joined")
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)
        self.assertEqual(self.names(), ["netplan-wlan0-" + HOME], "nothing new for a saved network")

    def test_forget(self):
        net = self.start()
        n, _ = net.join(UP, UP_PW)
        self.done(n)
        n, _ = net.forget(HOME)
        j = self.done(n)
        self.assertEqual(j["result"], "forgotten")
        self.assertEqual(self.names(), [UP])
        n, _ = net.forget(UP)  # the one in use
        self.assertEqual(self.done(n)["result"], "forgotten")
        st = self.settled()
        self.assertEqual((self.names(), st["saved"], st["wifi"]["connected"]), ([], [], False))
        n, _ = net.forget(UP)
        self.assertEqual(self.done(n)["result"], "failed", "nothing to forget")

    def test_a_trial_left_by_a_crash(self):
        w = world()
        w["profiles"].append({"id": network.TRIAL + UP, "uuid": "11111111-2222-3333-4444-555555555555",
                              "ssid": UP, "psk": UP_PW, "key_mgmt": "wpa-psk", "autoconnect": False})
        self.start(w)
        self.wait(lambda: self.names() == ["netplan-wlan0-" + HOME])
        self.assertTrue([r for r in self.logged if r["kind"] == "network_trial_cleared"])

    def test_no_password_is_ever_logged(self):
        net = self.start()
        for pw in ("first secret!", UP_PW):
            n, _ = net.join(UP, pw)
            self.done(n)
        text = json.dumps(self.logged)
        self.assertNotIn("first secret!", text)
        self.assertNotIn(UP_PW, text)

    def test_no_check_a_network_without_internet_goes_back(self):
        """The Pi's NetworkManager has no connectivity check: it says full for
        any network that's up. Our probe decides, so a network with no way
        out isn't kept over the one that had it."""
        net = self.start(world(check=False))
        self.assertEqual(self.nm("networking", "connectivity")[1].strip(), "full")
        self.assertFalse(net.check_on)
        self.assertEqual(net.wire()["connectivity"], "full", "Couchmix Home, probed")
        n, _ = net.join(PRINTER, PRINTER_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "no_internet", HOME))
        st = self.settled()
        self.assertEqual((st["wifi"]["ssid"], st["saved"]), (HOME, [HOME]))
        n, _ = net.join(UP, UP_PW)
        self.assertEqual(self.done(n)["result"], "joined")
        self.assertEqual(self.settled()["wifi"]["ssid"], UP)

    def test_no_check_the_network_in_use_without_internet_says_so(self):
        """Nothing before it, a network with no way out is kept (no worse
        off), and its status says it has no internet, not full."""
        net = self.start(world(check=False, active={"wlan0": None, "eth0": None}))
        n, _ = net.join(PRINTER, PRINTER_PW)
        self.assertEqual(self.done(n)["error"], "no_internet")
        self.assertEqual(self.settled()["connectivity"], "limited")
        self.assertFalse(net.online())

    def test_what_it_refuses(self):
        net = self.start()
        self.assertEqual(net.join("", "12345678")[1], "bad_ssid")
        self.assertEqual(net.join("x" * 33, "12345678")[1], "bad_ssid")
        self.assertEqual(net.join(UP, "short")[1], "bad_password")
        self.assertEqual(net.forget(None)[1], "bad_ssid")

    # ── the way back ──
    def quick(self, again=(0.3, 0.5)):
        """The way back's timings shortened, and nmcli's wait for a
        connection 1 s, so it can run out in a test."""
        for name, v in (("BACK_AGAIN_S", again), ("BACK_TICK_S", (0.1, 0.1)), ("BACK_SLOW_S", 1.0),
                        ("JOIN_S", 1)):
            self.addCleanup(setattr, network, name, getattr(network, name, None))
            setattr(network, name, v)

    def history(self, n, timeout=20.0):
        """Job n's states until it's done: (state, result, slow), as they
        changed."""
        seen = []

        def step():
            j = self.net.wire()["job"]
            if j and j["n"] == n:
                k = (j["state"], j["result"], j.get("slow"))
                if not seen or seen[-1] != k:
                    seen.append(k)
                return j["state"] == "done"
        self.wait(step, timeout)
        self.wait(self.jobs_idle)
        return seen

    def falling_back(self):
        return self.wait(lambda: (self.net.wire()["job"] or {}).get("state") == "falling_back")

    def fallbacks(self):
        return [r for r in self.logged if r["kind"] == "network_fallback"]

    def test_the_old_network_refusing_the_console_after_a_wrong_password(self):
        """The hands-on case: after a wrong password on Azule-guest, Azule's
        access point (the same radio) refused the console for 108 s.
        NetworkManager's own try gave up meanwhile, and nmcli's wait ran
        out while NetworkManager was at it, so it said Azule hadn't come
        back. Now it's followed until it's back, never said to have failed
        on the way, and NetworkManager's attempts aren't started over."""
        self.quick()
        net = self.start(world(refuse_s=5, give_up_s=1.5, back_s=0.2))
        n, _ = net.join(UP, "not the password")
        seen = self.history(n)
        j = net.wire()["job"]
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "wrong_password", HOME))
        self.assertEqual([s for s in seen if s[0] == "done"], [("done", "fell_back", True)], "never failed")
        self.assertIn(("falling_back", None, True), seen, "said it's still trying")
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)
        self.assertEqual(self.restarts(), 0, "NetworkManager's attempts weren't started over")
        ups = self.fallbacks()
        self.assertTrue(ups and all(u["ok"] for u in ups), "asked for again once NetworkManager gave up")

    def test_nmclis_wait_running_out_isnt_the_end(self):
        """NetworkManager doesn't bring the old network back by itself, and
        once asked it keeps at it for longer than nmcli would wait. That's
        not a failure: it's followed until it's up."""
        self.quick()
        net = self.start(world(autoconnect_back=False, refuse_s=5))
        n, _ = net.join(UP, "not the password")
        seen = self.history(n)
        self.assertEqual([s for s in seen if s[0] == "done"], [("done", "fell_back", True)])
        self.assertEqual(net.wire()["job"]["back_to"], HOME)
        self.assertEqual(len(self.fallbacks()), 1, "asked once, then left to it")
        self.assertEqual(self.restarts(), 0)

    def test_joining_the_network_on_its_way_back_follows_it(self):
        """In the hands-on case the user joined Azule by hand meanwhile,
        which started NetworkManager's attempt over. The way back holds
        nothing up, and a join of its network follows it."""
        self.quick(again=(5,))
        net = self.start(world(refuse_s=3))
        n, _ = net.join(UP, "not the password")
        self.falling_back()
        n2, err = net.join(HOME)
        self.assertIsNone(err, "not busy")
        j = self.done(n2)
        self.assertEqual((j["result"], j["error"]), ("joined", None))
        self.assertEqual((self.restarts(), self.fallbacks()), (0, []), "followed, not brought up again")
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)

    def test_another_join_on_the_way_back_goes_back_there_too(self):
        self.quick(again=(5,))
        net = self.start(world(refuse_s=3))
        n, _ = net.join(UP, "not the password")
        self.falling_back()
        n2, err = net.join(NEIGH, "not this one either")
        self.assertIsNone(err)
        j = self.done(n2, timeout=20)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "wrong_password", HOME))
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)
        self.assertEqual(self.names(), ["netplan-wlan0-" + HOME])


class Fake(NetworkTests, unittest.TestCase):
    def make(self, w):
        self.fake = fake_nmcli.Fake(w, sleep=lambda s: None)
        self.nm = Nmcli("nmcli", run=self.fake.run)

    def restarts(self):
        return self.fake.w.get("restarts", 0)

    def test_idle_poll_rejoins_last_successful_wifi_when_it_returns(self):
        w = world()
        w["profiles"][0]["timestamp"] = 100
        w["profiles"].append(dict(w["profiles"][0], id=UP, ssid=UP, uuid="older", timestamp=90))
        net = self.start(w)
        # Losing the AP leaves another saved network in range.
        self.fake.w["active"]["wlan0"] = None
        ap = self.fake.w["aps"].pop(0)
        net.do_refresh("poll")
        self.assertFalse(self.fake.activating("wlan0"))
        self.fake.w["aps"].append(ap)
        self.fake.w["join_s"] = 60
        net.do_refresh("poll")
        self.assertEqual(self.fake.activating("wlan0"), HOME_UUID)
        net.do_refresh("poll")
        self.assertEqual(self.restarts(), 0, "an association in progress gets to finish")
        self.fake.w["activating"]["wlan0"]["until"] = time.monotonic()
        self.assertEqual(self.settled()["wifi"]["uuid"], HOME_UUID)
        net.do_refresh("poll")
        self.assertEqual(sum(e["kind"] == "network_reconnect" for e in self.logged), 1)

    def test_idle_poll_respects_disabled_and_explicitly_disconnected_wifi(self):
        w = world()
        w["active"]["wlan0"] = None
        w["profiles"][0]["timestamp"] = 100
        net = self.start(w)
        dev = self.fake.wifi()
        for profile_auto, device_auto, reason in ((False, "yes", "0 (none)"), (True, "no", "0 (none)"),
                                                  (True, "yes", "39 (user requested)")):
            with self.subTest(profile_auto=profile_auto, device_auto=device_auto, reason=reason):
                dev.update(auto=device_auto, reason=reason)
                self.fake.w["profiles"][0]["autoconnect"] = profile_auto
                net.do_refresh("poll")
                self.assertFalse(any(e["kind"] == "network_reconnect" for e in self.logged))

    def test_ethernet_when_plugged_in(self):
        w = world()
        w["devices"][1]["plugged"] = True
        w["active"]["eth0"] = fake_nmcli.ETH_UUID
        net = self.start(w)
        st = net.wire()
        self.assertEqual((st["ethernet"]["device"], st["ethernet"]["connected"]), ("eth0", True))

    def test_one_job_at_a_time(self):
        gate = threading.Event()
        net = self.start()
        self.fake.sleep = lambda s: gate.wait(5)
        self.fake.w["join_s"] = 1
        n, _ = net.join(UP, UP_PW)
        self.wait(lambda: net.wire()["job"]["state"] == "connecting")
        self.assertEqual(net.join(HOME)[1], "busy")
        self.assertEqual(net.forget(HOME)[1], "busy")
        gate.set()
        self.assertEqual(self.done(n)["result"], "joined")

    def test_addresses_read_with_the_network(self):
        self.logged = []
        self.make(world())
        addrs = [["192.168.1.23"]]
        net = self.net = Network(self.nm, self.log, scan_wait=0, probe=self.truth, addresses=lambda: list(addrs[0]))
        net.start()
        self.addCleanup(net.stop)
        self.wait(lambda: net.wire()["addresses"] == ["192.168.1.23"])
        st = net.wire()
        st["addresses"].append("mine")
        self.assertEqual(net.wire()["addresses"], ["192.168.1.23"], "a copy goes out")
        addrs[0] = ["192.168.1.23", "fd00::23"]  # an IPv6 address came up
        net.do_refresh("monitor")
        self.assertEqual(net.wire()["addresses"], ["192.168.1.23", "fd00::23"])
        # No nmcli: the addresses still read.
        net2 = Network(Nmcli("/nonexistent/nmcli"), self.log, scan_wait=0, addresses=lambda: ["10.0.0.5"])
        net2.do_refresh("start")
        self.assertEqual((net2.wire()["available"], net2.wire()["addresses"]), (False, ["10.0.0.5"]))

    def test_no_nmcli(self):
        self.logged = []
        self.nm = Nmcli("/nonexistent/nmcli")
        net = self.net = Network(self.nm, self.log, scan_wait=0)
        net.start()
        self.addCleanup(net.stop)
        self.wait(lambda: net.st["available"] is False)
        st = net.wire()
        self.assertEqual((st["wifi"], st["networks"], st["error"]), (None, [], "nmcli isn't installed"))
        n, _ = net.join(UP, UP_PW)
        self.assertEqual(self.done(n)["error"], "no_network_manager")

    def test_a_scan(self):
        net = self.start()
        self.assertTrue(net.scan())
        self.assertFalse(net.scan(), "not again so soon")
        self.wait(lambda: net.wire()["scanned"])
        self.assertIn(["dev", "wifi", "rescan", "ifname", "wlan0"], self.fake.calls)

    def test_the_trial_kept_if_it_is_the_one_up(self):
        w = world()
        trial = {"id": network.TRIAL + UP, "uuid": "11111111-2222-3333-4444-555555555555", "ssid": UP,
                 "psk": UP_PW, "key_mgmt": "wpa-psk", "autoconnect": False}
        w["profiles"].append(trial)
        w["active"]["wlan0"] = trial["uuid"]
        self.start(w)
        self.wait(lambda: UP in self.names())
        self.assertEqual(self.names(), sorted(["netplan-wlan0-" + HOME, UP]))

    def test_a_trial_still_connecting_or_without_internet_at_start_goes(self):
        """A restart mid-join (a deploy, a crash): a trial still connecting
        isn't kept as the network before anyone knows its password works,
        and nor is one that's up with no internet."""
        for ssid, psk, how in ((UP, UP_PW, "activating"), (PRINTER, PRINTER_PW, "activated")):
            w = world()
            trial = {"id": network.TRIAL + ssid, "uuid": "11111111-2222-3333-4444-555555555555", "ssid": ssid,
                     "psk": psk, "key_mgmt": "wpa-psk", "autoconnect": False}
            w["profiles"].append(trial)
            if how == "activating":
                w["active"]["wlan0"] = None
                w["activating"] = {"wlan0": [trial["uuid"], time.monotonic() + 3600]}
            else:
                w["active"]["wlan0"] = trial["uuid"]
            self.start(w)
            self.wait(lambda: self.names() == ["netplan-wlan0-" + HOME])
            rec = self.wait(lambda: next((r for r in self.logged if r["kind"] == "network_trial_cleared"), None))
            self.assertEqual(rec["state"], how)
            self.net.stop()

    def test_a_check_that_never_answers_isnt_a_yes(self):
        """NetworkManager's check on a network that drops what it's sent
        doesn't answer: that's not internet, and it goes back."""
        net = self.start(world(check_hangs=True))
        n, _ = net.join(PRINTER, PRINTER_PW)
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "no_internet", HOME))
        rec = next(r for r in self.logged if r["kind"] == "network_join")
        self.assertEqual(rec["connectivity"], "unknown")

    def test_a_check_that_never_answers_keeps_a_network_when_there_was_none(self):
        net = self.start(world(check_hangs=True, active={"wlan0": None, "eth0": None}))
        n, _ = net.join(UP, UP_PW)
        self.assertEqual(self.done(n)["result"], "joined", "no worse off")

    def test_the_way_back_is_networkmanagers_own(self):
        """A failed join: NetworkManager autoconnects the old network, which
        takes a few seconds on a real one. That's waited for: a con up over
        it would start it over, another drop and association."""
        net = self.start(world(back_s=0.8))
        n, _ = net.join(UP, "not the password")
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "wrong_password", HOME))
        ups = [c for c in self.fake.calls if "up" in c]
        self.assertEqual(len(ups), 1, f"only the trial's: {ups}")
        self.assertTrue([r for r in self.logged if r["kind"] == "network_came_back"])
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)

    def test_the_way_back_brought_up_when_networkmanager_doesnt(self):
        self.quick(again=(0.3,))
        net = self.start(world(autoconnect_back=False))
        n, _ = net.join(UP, "not the password")
        j = self.done(n)
        self.assertEqual(j["result"], "fell_back")
        self.assertIn(["-w", "0", "con", "up", "uuid", HOME_UUID], self.fake.calls, "asked for, not waited on")

    def test_joining_a_network_networkmanager_is_bringing_up_follows_it(self):
        """Offline, NetworkManager autoconnecting Couchmix Home, and Join on
        it: followed, not started over."""
        w = world(active={"wlan0": None, "eth0": None})
        w["activating"] = {"wlan0": [HOME_UUID, time.monotonic() + 1.0]}
        self.quick()
        net = self.start(w)
        n, _ = net.join(HOME)
        self.assertEqual(self.done(n)["result"], "joined")
        self.assertEqual(self.restarts(), 0)
        self.assertFalse([c for c in self.fake.calls if "up" in c])

    def test_stopping_on_the_way_back_leaves_networkmanager_at_it(self):
        """couchmix-system stopping mid-way back (a deploy) with nothing
        activating the old network (NetworkManager's autoconnect blocked):
        it's asked for once more, so the console isn't left off."""
        self.quick(again=(600,))
        net = self.start(world(autoconnect_back=False))
        net.join(UP, "not the password")
        self.falling_back()
        self.assertNotIn(["-w", "0", "con", "up", "uuid", HOME_UUID], self.fake.calls)
        net.stop()
        self.assertIn(["-w", "0", "con", "up", "uuid", HOME_UUID], self.fake.calls)

    def test_forgetting_the_network_on_its_way_back_ends_it(self):
        self.quick(again=(0.3,))
        net = self.start(world(autoconnect_back=False, refuse_s=600))
        net.join(UP, "not the password")
        self.wait(self.fallbacks)
        n, err = net.forget(HOME)
        self.assertIsNone(err, "not busy")
        self.assertEqual(self.done(n)["result"], "forgotten")
        ups = len([c for c in self.fake.calls if "up" in c])
        time.sleep(1.0)
        self.assertEqual(len([c for c in self.fake.calls if "up" in c]), ups, "nothing to go back to")
        self.assertIsNone(net.back)

    def test_the_old_connection_deleted_meanwhile(self):
        """The only way it fails: the old network's connection gone (deleted
        from ssh, say). Nothing's trying then."""
        self.quick(again=(0.3, 0.3))
        net = self.start(world(autoconnect_back=False, refuse_s=600, give_up_s=0.3))
        n, _ = net.join(UP, "not the password")
        self.wait(self.fallbacks)
        self.fake.nmcli(["con", "delete", "uuid", HOME_UUID])
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fallback_failed", "wrong_password", HOME))

    def test_a_long_way_back_says_whether_its_in_range(self):
        self.quick(again=(600,))
        self.addCleanup(setattr, network, "BACK_LONG_S", network.BACK_LONG_S)
        network.BACK_LONG_S = 1.5
        net = self.start(world(autoconnect_back=False))
        net.join(UP, "not the password")
        j = self.wait(lambda: (lambda j: j if j.get("long") else None)(net.wire()["job"]))
        self.assertEqual((j["state"], j["slow"], j["in_range"], j["following"]), ("falling_back", True, True, True))
        self.fake.w["aps"] = [a for a in self.fake.w["aps"] if a["ssid"] != HOME]
        net.refresh()
        self.wait(lambda: net.wire()["job"]["in_range"] is False)
        self.assertEqual(net.wire()["job"]["state"], "falling_back", "not given up on")


    # ── the way back's corner cases ──
    @staticmethod
    def also_saved(w, ssid, uuid, psk=None, key_mgmt="wpa-psk", name=None):
        w["profiles"].append({"id": name or ssid, "uuid": uuid, "ssid": ssid, "psk": psk, "key_mgmt": key_mgmt,
                              "autoconnect": True})

    def ups_of(self, uuid):
        return [c for c in self.fake.calls if c[-2:] == ["uuid", uuid] and "up" in c]

    def test_a_join_that_fails_before_bringing_anything_up_leaves_the_way_back_going(self):
        """A join during a way back took it over at once, so one that ended
        before bringing anything up (a saved WEP network, which the launcher
        sends without a password; its connection not made; a bug) left
        nothing asking for the old network, and with NetworkManager's
        autoconnect blocked the console stayed offline."""
        for how in ("unsupported", "add", "bug"):
            self.quick(again=(0.3, 0.3))
            w = world(autoconnect_back=False, refuse_s=1.5, give_up_s=0.3)
            self.also_saved(w, GARAGE, "aaaaaaaa-1111-2222-3333-444444444444", psk="12345", key_mgmt="none")
            net = self.start(w)
            net.join(UP, "not the password")
            self.falling_back()
            self.wait(self.fallbacks)
            if how == "add":
                run = self.nm.run
                self.nm.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 4, "", "Error: failed.") \
                    if argv[1:3] == ["con", "add"] else run(argv, **kw)
                n2, _ = net.join(NEIGH, "not yours!")
            elif how == "bug":
                net.add_trial = lambda *a: 1 / 0
                n2, _ = net.join(NEIGH, "not yours!")
            else:
                n2, _ = net.join(GARAGE)
            j = self.done(n2)
            self.assertEqual((j["result"], j["error"]), ("failed", "unsupported" if how == "unsupported" else "failed"))
            self.assertEqual(net.wire()["back"], HOME, how)
            self.wait(lambda: self.settled()["wifi"]["connected"], timeout=10)
            self.assertEqual(net.wire()["wifi"]["ssid"], HOME, how)
            self.assertIsNone(net.wire()["back"])
            net.stop()

    def test_joining_a_saved_network_networkmanager_is_trying_with_a_wrong_password(self):
        """Offline, NetworkManager trying Couchmix Home with a saved password
        that's wrong now (the router's changed), and Join on it: its attempt
        was followed, and asked for again every minute for ever, "Still
        trying" and never "That password didn't work". Only its attempt is
        followed: then the join tries itself, and says why."""
        self.quick(again=(0.3, 0.3))
        w = world(active={"wlan0": None, "eth0": None})
        w["profiles"][0]["psk"] = "the old password"
        w["activating"] = {"wlan0": {"uuid": HOME_UUID, "until": time.monotonic() + 0.5, "give_up": None,
                                     "fail": "Secrets were required, but not provided"}}
        net = self.start(w)
        n, _ = net.join(HOME)
        self.wait(lambda: net.wire()["job"]["following"])
        j = self.done(n, timeout=10)
        self.assertEqual((j["result"], j["error"], j["following"]), ("failed", "wrong_password", False))
        self.assertEqual(self.restarts(), 0, "NetworkManager's attempt wasn't started over")
        self.assertEqual(len(self.ups_of(HOME_UUID)), 1, "tried once, by the join")
        self.assertIsNone(net.back)

    def test_following_networkmanager_keeps_the_way_back_it_took_over(self):
        """A join of a network NetworkManager is bringing up, during another
        network's way back: if it doesn't come up, the way back goes on."""
        self.quick(again=(0.3, 0.3))
        up_uuid = "cccccccc-1111-2222-3333-444444444444"
        w = world(autoconnect_back=False, refuse_s=1.0)
        self.also_saved(w, UP, up_uuid, psk="an old password")
        net = self.start(w)
        net.join(NEIGH, "not this one")
        self.falling_back()
        self.fake.w["activating"] = {"wlan0": {"uuid": up_uuid, "until": time.monotonic() + 0.3, "give_up": None,
                                               "fail": "Secrets were required, but not provided"}}
        n2, _ = net.join(UP)
        j = self.wait(lambda: (lambda j: j if j["n"] == n2 and j["state"] in ("falling_back", "done") else None)(
            net.wire()["job"]), timeout=10)
        self.assertEqual((j["error"], j["back_to"]), ("wrong_password", HOME))
        j = self.done(n2, timeout=10)
        self.assertEqual((j["result"], j["back_to"]), ("fell_back", HOME))
        self.assertEqual(self.settled()["wifi"]["ssid"], HOME)

    def test_another_connection_for_the_same_name_is_being_back(self):
        """Enter password on the network in use keeps the trial as "X 2":
        two connections for one name. NetworkManager bringing up the other
        one is being back on it (a join of it: joined), not "Couldn't join X
        ... On X now"."""
        home2 = "bbbbbbbb-1111-2222-3333-444444444444"
        # A join of Couchmix Home following NetworkManager's attempt at one
        # connection, and the other comes up.
        self.quick(again=(30,))
        w = world(active={"wlan0": None, "eth0": None})
        self.also_saved(w, HOME, home2, psk=HOME_PW, name=HOME + " 2")
        w["activating"] = {"wlan0": {"uuid": home2, "until": time.monotonic() + 0.3, "give_up": None,
                                     "fail": "x"}}
        net = self.start(w)
        n, _ = net.join(HOME)
        self.wait(lambda: net.back is not None)
        self.fake.w["active"]["wlan0"] = HOME_UUID
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["instead"]), ("joined", None, False))
        net.stop()
        # The way back to one, and the other comes up.
        self.quick(again=(600,))
        w = world(autoconnect_back=False)
        self.also_saved(w, HOME, home2, psk=HOME_PW, name=HOME + " 2")
        net = self.start(w)
        n, _ = net.join(UP, "not the password")
        self.falling_back()
        self.fake.w["active"]["wlan0"] = home2
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"], j["instead"]),
                         ("fell_back", "wrong_password", HOME, False))

    def test_networkmanager_choosing_another_saved_network(self):
        """The way back's other end: while the old network's access point
        refuses the console, NetworkManager brings up another saved one.
        That's left to it, and it's the end: online, on that one."""
        self.quick(again=(0.3, 0.3))
        up_uuid = "cccccccc-1111-2222-3333-444444444444"
        w = world(autoconnect_back=False, refuse_s=600)
        self.also_saved(w, UP, up_uuid, psk=UP_PW)
        net = self.start(w)
        n, _ = net.join(NEIGH, "not this one")
        self.falling_back()
        self.wait(self.fallbacks)
        ups = len(self.fallbacks())
        self.fake.w["active"]["wlan0"] = None
        self.fake.w["activating"] = {"wlan0": {"uuid": up_uuid, "until": time.monotonic() + 0.8, "give_up": None,
                                               "fail": None}}
        time.sleep(0.5)
        self.assertEqual(len(self.fallbacks()), ups, "NetworkManager at another network: left to it")
        self.fake.w["refused_until"] = 0
        j = self.done(n)
        self.assertEqual((j["result"], j["error"], j["back_to"], j["instead"]),
                         ("fell_back", "wrong_password", UP, True))
        self.assertEqual(self.restarts(), 0)

    def test_a_saved_networks_join_outlasting_nmclis_wait(self):
        """A join of a saved network whose activation outlasts nmcli's wait
        (rc 3), NetworkManager still at it: the way back brings the old
        network up at once, not after a quiet spell, since that activation
        is the join's own."""
        self.quick(again=(30,))
        up_uuid = "cccccccc-1111-2222-3333-444444444444"
        w = world()
        self.also_saved(w, UP, up_uuid, psk=UP_PW)
        net = self.start(w)
        self.fake.w["refused_until"] = time.monotonic() + 3
        n, _ = net.join(UP)
        j = self.done(n, timeout=10)
        self.assertEqual((j["result"], j["error"], j["back_to"]), ("fell_back", "out_of_range", HOME))
        self.assertEqual(len(self.ups_of(HOME_UUID)), 1)
        self.assertEqual(self.restarts(), 1, "the join's own attempt, taken down for the old network")

    def test_networkmanagers_own_tries_arent_started_over(self):
        """NetworkManager tries again by itself after a failed attempt (a
        second or so later). The way back waits out a quiet spell before it
        asks, so it doesn't start those over."""
        self.quick(again=(2,))
        net = self.start(world(refuse_s=1.5, give_up_s=0.4))
        n, _ = net.join(UP, "not the password")
        self.falling_back()
        # NetworkManager's autoconnect of Couchmix Home gives up, then tries
        # again 0.5 s later, and that one comes up once the refusal is over.
        self.wait(lambda: not self.fake.w.get("activating") and not self.fake.w["active"]["wlan0"])
        time.sleep(0.5)
        self.fake.w["activating"] = {"wlan0": {"uuid": HOME_UUID, "until": time.monotonic() + 0.2, "give_up": None,
                                               "fail": None}}
        j = self.done(n)
        self.assertEqual((j["result"], j["back_to"]), ("fell_back", HOME))
        self.assertEqual((self.fallbacks(), self.restarts()), ([], 0))

    def test_stopping_leaves_networkmanager_at_another_network(self):
        """Mid-way back, NetworkManager activating another saved network,
        and the service stops (a deploy): that's left to it, as the way back
        leaves it, not replaced with the old network."""
        self.quick(again=(600,))
        up_uuid = "cccccccc-1111-2222-3333-444444444444"
        w = world(autoconnect_back=False)
        self.also_saved(w, UP, up_uuid, psk=UP_PW)
        net = self.start(w)
        net.join(NEIGH, "not this one")
        self.falling_back()
        self.fake.w["activating"] = {"wlan0": {"uuid": up_uuid, "until": time.monotonic() + 3, "give_up": None,
                                               "fail": None}}
        time.sleep(0.3)
        net.stop()
        self.assertEqual(self.restarts(), 0)
        self.assertEqual(self.ups_of(HOME_UUID), [])

    def test_a_way_back_goes_on_after_a_restart(self):
        """The service restarting mid-way back (a deploy, a crash) while
        NetworkManager was at the old network: nothing was asked for at the
        stop, then NetworkManager gave up on it, and the console stayed
        offline. The way back is written down and carried on."""
        import tempfile
        tmp = tempfile.mkdtemp(prefix="couchmix-back-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = self.back_file = os.path.join(tmp, "way-back.json")
        self.quick(again=(0.3, 0.3))
        net = self.start(world(refuse_s=2.5, give_up_s=1.0))
        net.join(UP, "not the password")
        self.falling_back()
        self.wait(lambda: self.fake.activating("wlan0") == HOME_UUID)
        net.stop()
        rec = [r for r in self.logged if r["kind"] == "network_back_ended"][-1]
        self.assertEqual((rec["state"], rec["up"], rec["kept"]), ("activating", None, True))
        self.assertTrue(os.path.exists(path))
        # NetworkManager gives up meanwhile; a new couchmix-system carries on.
        self.wait(lambda: (self.fake.settle(), not self.fake.activating("wlan0"))[1])
        self.assertFalse(self.fake.w["active"]["wlan0"])
        self.logged = []
        self.net = Network(self.nm, self.log, scan_wait=0, probe=self.truth, back_file=path)
        self.net.start()
        self.addCleanup(self.net.stop)
        self.wait(lambda: self.net.wire()["back"] == HOME)
        self.wait(lambda: self.settled()["wifi"]["connected"], timeout=10)
        self.assertEqual(self.net.wire()["wifi"]["ssid"], HOME)
        self.assertFalse(os.path.exists(path))
        self.assertTrue([r for r in self.logged if r["kind"] == "network_back_resumed" and r["ok"]])

    def test_way_back_refuses_symlinks_with_o_nofollow_and_redacts_stderr_psk(self):
        import stat
        import tempfile
        self.logged = []
        tmp = tempfile.mkdtemp(prefix="couchmix-nofollow-")
        self.addCleanup(shutil.rmtree, tmp, True)
        victim = os.path.join(tmp, "victim.txt")
        with open(victim, "w") as f:
            f.write("untouched")
        back = os.path.join(tmp, "way-back.json")
        os.symlink(victim, back + ".new")
        net = Network(Nmcli("fake", run=lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", "")),
                      self.log, scan_wait=0, probe=self.truth, back_file=back)
        net.write_back({"uuid": HOME_UUID, "ssid": HOME, "was_online": True})
        with open(victim) as f:
            self.assertEqual(f.read(), "untouched", "symlink .new was not followed")
        self.assertFalse(os.path.exists(back))
        os.unlink(back + ".new")
        net.write_back({"uuid": HOME_UUID, "ssid": HOME, "was_online": True})
        self.assertEqual(stat.S_IMODE(os.stat(back).st_mode), 0o600)
        os.unlink(back)
        os.symlink(victim, back)
        net.resume_back()
        with open(victim) as f:
            self.assertEqual(f.read(), "untouched", "symlink way-back.json was not read or removed")
        # Any password echoed by nmcli stderr on add_trial failure is redacted.
        secret = "SuperSecretPSK!"
        bad_nm = Nmcli("fake", run=lambda argv, **k: subprocess.CompletedProcess(
            argv, 2, "", f"Error: invalid wifi-sec.psk '{secret}'\n"))
        net2 = Network(bad_nm, self.log, scan_wait=0, probe=self.truth)
        u, err = net2.add_trial("wlan0", UP, secret, "psk")
        self.assertIsNone(u)
        self.assertNotIn(secret, err)
        self.assertIn("<redacted>", err)

    def test_forgetting_another_network_leaves_the_way_back_going(self):
        """A forget of another network during a way back is the state's job,
        so the way back's own job isn't: back says what's coming back."""
        self.quick(again=(0.3, 0.3))
        w = world(autoconnect_back=False, refuse_s=1.5)
        self.also_saved(w, UP, "cccccccc-1111-2222-3333-444444444444", psk=UP_PW)
        net = self.start(w)
        net.join(NEIGH, "not this one")
        self.falling_back()
        self.assertEqual(net.wire()["back"], HOME)
        n2, _ = net.forget(UP)
        self.assertEqual(self.done(n2)["result"], "forgotten")
        self.assertEqual(net.wire()["back"], HOME, "still going")
        self.wait(lambda: self.settled()["wifi"]["connected"], timeout=10)
        self.assertIsNone(net.wire()["back"])


@unittest.skipUnless(dbusmock and shutil.which("nmcli"), "needs python-dbusmock and nmcli (system/sim/nm)")
class Dbusmock(NetworkTests, dbusmock.DBusTestCase if dbusmock else unittest.TestCase):
    """The same, through the real nmcli."""

    @classmethod
    def setUpClass(cls):
        cls.start_system_bus()
        cls.dbus_con = cls.get_dbus(system_bus=True)

    def tearDown(self):
        if getattr(self, "proc", None):
            self.proc.terminate()
            self.proc.wait()

    def make(self, w):
        from dbusmock.templates import networkmanager as t
        self.proc, obj = self.spawn_server_template("networkmanager", {}, stdout=subprocess.DEVNULL)
        M = dbusmock.MOCK_IFACE
        mock = self.mock = nm_mock.install(self.dbus_con)
        mock.SetWorld(json.dumps({a["ssid"]: {"psk": a.get("psk") if a.get("security") else None,
                                              "internet": a.get("internet", False), "portal": a.get("portal", False)}
                                  for a in w["aps"]}), bool(w.get("autoconnect_back")), w.get("check", True),
                      float(w.get("refuse_s") or 0), float(w.get("give_up_s") or 0))
        wlan = obj.AddWiFiDevice("wlan0", "wlan0", t.DeviceState.DISCONNECTED, dbus_interface=M)
        # Which network is in use, for nmcli's IN-USE: the template has none.
        dbus.Interface(self.dbus_con.get_object(nm_mock.NM, wlan), M).AddProperty(
            nm_mock.WIRELESS, "ActiveAccessPoint", dbus.ObjectPath("/"))
        flags = {"": 0, "WPA2": 0x100, "WPA1 WPA2": 0x100, "WPA2 WPA3": 0x100, "WPA3": 0x400, "WEP": 0}
        aps = {}
        for i, a in enumerate(w["aps"]):
            ap = obj.AddAccessPoint(wlan, f"ap{i}", a["ssid"], "00:11:22:33:44:%02X" % i, 2, 2412 + 5 * i, 5400,
                                    a["signal"], flags[a["security"]], dbus_interface=M)
            if a["security"] == "WEP":
                obj.SetProperty(ap, nm_mock.AP, "Flags", dbus.UInt32(1), dbus_interface=M)
            aps[a["ssid"]] = ap
        for p in w["profiles"]:
            path = obj.AddWiFiConnection(wlan, "c" + p["uuid"][:8], p["ssid"], "wpa-psk", dbus_interface=M)
            nm_mock.give_update2(self.dbus_con, path)
            # The template names it as its network, with a uuid of its own:
            # as the world has it instead, and with its password.
            nm_mock.update(self.dbus_con, path, {
                "connection": {"id": p["id"], "uuid": p["uuid"], "autoconnect": dbus.Boolean(p["autoconnect"])},
                "802-11-wireless-security": {"key-mgmt": "wpa-psk", "psk": p.get("psk") or ""}})
            if w["active"].get("wlan0") == p["uuid"]:
                obj.AddActiveConnection([wlan], path, aps.get(p["ssid"], "/"), "a" + p["uuid"][:8],
                                        t.NMActiveConnectionState.NM_ACTIVE_CONNECTION_STATE_ACTIVATED,
                                        dbus_interface=M)
                obj.SetProperty(wlan, nm_mock.WIRELESS, "ActiveAccessPoint",
                                dbus.ObjectPath(aps.get(p["ssid"], "/")), dbus_interface=M)
        up = w["active"].get("wlan0")
        if up:
            a = next((a for a in w["aps"] if a["ssid"] == next(p["ssid"] for p in w["profiles"]
                                                                if p["uuid"] == up)), {})
            full = a.get("internet") or not w.get("check", True)
            obj.SetConnectivity(dbus.UInt32(4 if full else 3), dbus_interface=M)
        else:
            obj.SetConnectivity(dbus.UInt32(1), dbus_interface=M)
        self.nm = Nmcli("nmcli")
        # ConnectivityCheckAvailable: a property added to the mock shows to
        # python-dbus but not to dbus-send, so it's the world's here; the
        # dbus-send answer is read in Pure, as the Pi gives it.
        self.nm.check_available = lambda: w.get("check", True)

    def restarts(self):
        return int(self.mock.Restarts())


if __name__ == "__main__":
    unittest.main()
