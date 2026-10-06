#!/usr/bin/env python3
"""Wi-Fi (milestone 018): couchmix_system/network.py against NetworkManager,
faked two ways, with the same tests:

  - Fake: the sim's pretend nmcli (system/sim/fake_nmcli.py), in process.
    Standard library only, so it runs anywhere.
  - Dbusmock: the real nmcli against python-dbusmock's NetworkManager
    template (nm_mock.py makes it join and fail as NetworkManager does).
    That checks what network.py reads and runs against nmcli itself, and
    so that the pretend one answers as it does. In Docker, from the repo
    root:

      docker build -t m18-nm-test system/sim/nm
      docker run --rm -v "$PWD/system":/system:ro -w /system m18-nm-test \\
        python3 -m unittest tests.test_network

Covered: what's read (the network in use, its signal, nearby networks one
per name, strongest first, saved ones, Ethernet only when plugged in);
joining a new network; a wrong password, a network out of range and one
with no internet, each falling back to the network that was in use; the
network in use joined again with a wrong password (the hands-on case);
forgetting; a trial connection left by a crash; and that no password is
ever logged. And, from milestone 018's review: a NetworkManager with no
connectivity check (the Pi's), which says full for any network, so a probe
of our own decides; a check that never answers; and NetworkManager's own
autoconnect of the old network waited for, not started over.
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
        self.assertTrue(password_ok("ab" * 32 if False else "0123456789abcdef" * 4))
        for bad in ("1234567", "a" * 65, "g" * 64, "café ole", "tab\there", None, 12345678):
            self.assertFalse(password_ok(bad), bad)

    def test_why_it_failed(self):
        self.assertEqual(classify(4, "Error: Connection activation failed: (7) Secrets were required, but not "
                                     "provided."), "wrong_password")
        self.assertEqual(classify(10, "Error: No network with SSID 'x' found."), "out_of_range")
        self.assertEqual(classify(4, "Error: Connection activation failed: (53) The Wi-Fi network could not be "
                                     "found."), "out_of_range")
        self.assertEqual(classify(3, "Error: Timeout expired (45 seconds)"), "out_of_range")
        self.assertEqual(classify(4, "Error: Connection activation failed: (5) IP configuration could not be "
                                     "reserved"), "no_internet")
        self.assertEqual(classify(4, "Error: something else"), "failed")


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
        self.probes = 0
        self.net = Network(self.nm, self.log, scan_wait=0, probe=self.truth)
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
        self.probes += 1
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
        self.assertEqual((w["device"], w["ssid"], w["connected"], w["enabled"]), ("wlan0", HOME, True, True))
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
        self.assertEqual(self.names(), sorted(["netplan-wlan0-" + HOME, HOME]))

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
        out isn't kept over the one that had it (milestone 018's review)."""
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


class Fake(NetworkTests, unittest.TestCase):
    def make(self, w):
        self.fake = fake_nmcli.Fake(w, sleep=lambda s: None)
        self.nm = Nmcli("nmcli", run=self.fake.run)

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
        and nor is one that's up with no internet (milestone 018's review)."""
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
        net = self.start(world(autoconnect_back=False))
        old, network.BACK_START_S = network.BACK_START_S, 0.3
        self.addCleanup(setattr, network, "BACK_START_S", old)
        n, _ = net.join(UP, "not the password")
        j = self.done(n)
        self.assertEqual(j["result"], "fell_back")
        self.assertIn(["-w", "45", "con", "up", "uuid", HOME_UUID], self.fake.calls)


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
        mock = nm_mock.install(self.dbus_con)
        mock.SetWorld(json.dumps({a["ssid"]: {"psk": a.get("psk") if a.get("security") else None,
                                              "internet": a.get("internet", False), "portal": a.get("portal", False)}
                                  for a in w["aps"]}), bool(w.get("autoconnect_back")), w.get("check", True))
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


if __name__ == "__main__":
    unittest.main()
