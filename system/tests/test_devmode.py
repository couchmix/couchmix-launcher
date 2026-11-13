#!/usr/bin/env python3
"""Developer mode in couchmix-system (devmode.py, milestone 020), over its
socket as the launcher uses it, with the real root helper's logic
(devhelper.py) behind a pretend systemctl over a pretend root: on and off,
the state the launcher draws, the enrolling code and its listener over
real TCP (the key added and nothing else, wrong codes, tries, a new code,
too many, the code running out, slow and crowding clients), and a console
setup.sh set up, which keeps its keys and can't be turned off.

Standard library only:

  python3 -m unittest tests.test_devmode      (from system/)
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_system import devhelper, devmode  # noqa: E402
from test_devhelper import ECDSA, ED, RSA, Run  # noqa: E402
from test_service import Base  # noqa: E402

# Writes its arguments where the test looks, then waits to be stopped, as
# avahi-publish (or mdns.py) would.
PUBLISHER = "import sys, time; open(sys.argv[1], 'w').write(repr(sys.argv[2:])); time.sleep(120)"


class DevBase(Base):
    def setUp(self):
        super().setUp()
        self.root = os.path.join(self.tmp, "root")
        self.paths = devhelper.Paths(self.root)
        self.helper_path = os.path.join(self.tmp, "couchmix-devmode")
        open(self.helper_path, "w").close()  # installed
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.keys = os.path.join(self.home, ".ssh", "authorized_keys")
        self.published = os.path.join(self.tmp, "published")
        self.inner = Run()  # what the helper runs, under the pretend systemctl
        self.ssh = "inactive"
        self.units = []  # the helper's units started, as systemctl was asked
        self.unit_rc = {}  # a unit's verb -> the exit code it ends with (as the helper would)
        self.patch(devmode, "TRY_GAP_S", 0.05)
        self.patch(devmode, "CONN_S", 2.0)

    def args(self, dry_run=True):
        a = super().args(dry_run)
        a.devmode_root, a.devmode_helper, a.devmode_port = self.root, self.helper_path, 0
        a.devmode_keys = self.keys
        a.devmode_groups = []  # whoever runs the tests isn't the console's user in the sudo group
        a.mdns_publish = f"{sys.executable} -c \"{PUBLISHER}\" {self.published}"
        return a

    def helper(self):
        h = devhelper.Helper(self.paths, run=self.inner, user=self.svc.devmode.user, as_user=lambda fn: fn(),
                             groups=[], out=lambda m: None)
        h.home = lambda: self.home
        return h

    def run_cmd(self, args, **kw):
        if args[:3] == ["systemctl", "is-active", "ssh.service"]:
            self.ran.append((time.monotonic(), list(args)))
            return subprocess.CompletedProcess(args, 0 if self.ssh == "active" else 3, self.ssh + "\n", "")
        if args[:3] == ["systemctl", "--no-ask-password", "start"]:
            self.ran.append((time.monotonic(), list(args)))
            unit = args[3]
            verb = unit.split("@")[1].split(".")[0]
            self.units.append(unit)
            if verb in self.unit_rc:
                return subprocess.CompletedProcess(args, self.unit_rc[verb], "", "Job failed. See journalctl.")
            time.sleep(0.2)  # a moment, as it takes
            try:
                getattr(self.helper(), verb)()
            except devhelper.Refused:
                return subprocess.CompletedProcess(args, 3, "", "")
            self.ssh = "active" if verb == "on" else "inactive"
            return subprocess.CompletedProcess(args, 0, "", "")
        return super().run_cmd(args, **kw)

    def dev(self, pred, timeout=5.0):
        """The first state since the last command whose devmode pred takes."""
        m = self.c.state(lambda m: pred(m["devmode"]), timeout)
        self.assertIsNotNone(m, "no such state")
        return m["devmode"]

    def turn_on(self):
        self.assertEqual(self.c.call("devmode", on=True)["ok"], True)
        self.dev(lambda d: d["busy"] == "on")
        return self.dev(lambda d: d["on"] and d["busy"] is None)

    def enroll(self):
        r = self.c.call("devmode_enroll", start=True)
        self.assertTrue(r["ok"], r)
        return self.dev(lambda d: d["enroll"] and d["enroll"]["code"])["enroll"]

    def send(self, port, msg, raw=None, host="127.0.0.1"):
        with socket.create_connection((host, port), timeout=5) as s:
            s.sendall(raw if raw is not None else (json.dumps(msg) + "\n").encode())
            f = s.makefile("rb")
            line = f.readline()
        return json.loads(line) if line else None

    def send_key(self, port, msg, accept=True):
        """The right code and a key: the first reply (it's on the TV), then
        Add key (accept) or Don't add, as the launcher asks for it, and the
        last reply. (first, last, the state while it waited)."""
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall((json.dumps(msg) + "\n").encode())
            f = s.makefile("rb")
            first = json.loads(f.readline())
            waiting = None
            if first.get("pending"):
                waiting = self.dev(lambda d: d["enroll"] and d["enroll"]["pending"])
                if accept is not None:
                    self.assertTrue(self.c.call("devmode_enroll", accept=accept)["ok"])
                line = f.readline()
                last = json.loads(line) if line else None
            else:
                last = first
        return first, last, waiting

    def logged_text(self):
        self.svc.log_f.flush()
        with open(os.path.join(self.tmp, "system.jsonl")) as f:
            return f.read()


class OnAndOff(DevBase):
    def test_the_state_before_anything(self):
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["available"], d["on"], d["locked"], d["busy"], d["enroll"], d["keys"]),
                         (True, False, None, None, None, 0))
        self.assertEqual(d["user"], self.svc.devmode.user)

    def test_on_then_off(self):
        self.start()
        d = self.turn_on()
        self.assertEqual((d["how"], d["ssh"], d["extras"], d["error"]), ("ui", "active", "installing", None))
        self.assertEqual(self.units, ["couchmix-devmode@on.service"])
        self.assertTrue(os.path.exists(self.paths.sudoers) and os.path.exists(self.paths.sshd_conf))
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        self.assertTrue(self.c.call("devmode", on=False)["ok"])
        d = self.dev(lambda d: not d["on"] and d["busy"] is None)
        self.assertEqual((d["ssh"], d["keys"], d["error"]), ("inactive", 0, None))
        self.assertFalse(os.path.exists(self.keys), "the keys go first")
        self.assertFalse(os.path.exists(self.paths.sudoers) or os.path.exists(self.paths.sshd_conf))
        self.assertEqual(self.units, ["couchmix-devmode@on.service", "couchmix-devmode@off.service"])

    def test_the_extras_followed_as_they_install(self):
        self.patch(devmode, "POLL_S", 0.1)
        self.start()
        self.turn_on()
        self.helper().extras()
        d = self.dev(lambda d: d["extras"] == "installed")
        self.assertIsNone(d["extras_error"])

    def test_a_job_that_fails_says_so(self):
        self.start()
        self.unit_rc["on"] = 1
        self.c.call("devmode", on=True)
        d = self.dev(lambda d: d["busy"] is None and d["error"])
        self.assertEqual((d["error"], d["on"]), ("failed", False))
        self.assertEqual(self.logged("devmode_job")[0]["ok"], False)

    def test_one_at_a_time(self):
        self.start()
        self.c.call("devmode", on=True)
        self.assertEqual(self.c.call("devmode", on=False), {"ok": False, "error": "busy", "reply_to": "devmode"})
        self.dev(lambda d: d["on"] and not d["busy"])

    def test_not_installed(self):
        os.remove(self.helper_path)
        self.start()
        self.assertEqual(self.c.call("devmode")["devmode"]["available"], False)
        self.assertEqual(self.c.call("devmode", on=True)["error"], "not_installed")
        self.assertEqual(self.units, [])
        self.assertEqual(self.c.call("devmode", on="yes")["error"], "on is true or false")

    def test_a_setup_sh_console_stays_on_and_keeps_its_keys(self):
        os.makedirs(os.path.dirname(self.paths.marker))
        with open(self.paths.marker, "w") as f:
            f.write("# setup.sh\n")
        devhelper.add_key(self.keys, devhelper.parse_key(RSA))
        self.ssh = "active"
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["on"], d["locked"], d["keys"], d["ssh"]), (True, "setup.sh", 1, "active"))
        self.assertEqual(self.c.call("devmode", on=False)["error"], "locked")
        self.assertEqual(self.c.call("devmode", on=True), {"ok": True, "reply_to": "devmode"}, "on already")
        time.sleep(0.3)
        self.assertEqual(self.units, [], "nothing started, either way")
        self.assertEqual(devhelper.count_keys(self.keys), 1)
        # A key can still be added there.
        e = self.enroll()
        _, r, _ = self.send_key(e["port"], {"code": e["code"], "key": ED})
        self.assertTrue(r["ok"], r)
        self.assertEqual(devhelper.count_keys(self.keys), 2)

    def test_marked_after_it_was_on_it_still_wont_go_off(self):
        self.start()
        self.turn_on()
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        os.makedirs(os.path.dirname(self.paths.marker), exist_ok=True)
        open(self.paths.marker, "w").close()
        self.assertEqual(self.c.call("devmode", on=False)["error"], "locked")
        self.assertTrue(os.path.exists(self.keys))
        self.assertTrue(os.path.exists(self.paths.sudoers))
        self.assertNotIn("couchmix-devmode@off.service", self.units)


class Enrolling(DevBase):
    def test_not_while_its_off(self):
        self.start()
        self.assertEqual(self.c.call("devmode_enroll", start=True)["error"], "not_on")

    def test_a_key_with_the_code(self):
        self.start()
        self.turn_on()
        e = self.enroll()
        self.assertRegex(e["code"], r"^\d{6}$")
        self.assertEqual((e["tries_left"], e["for_s"], e["ended"], e["key"]), (3, 300, None, None))
        for _ in range(100):
            if os.path.exists(self.published) and os.path.getsize(self.published):
                break
            time.sleep(0.02)
        with open(self.published) as f:
            self.assertEqual(eval(f.read()), ["-s", f"Couchmix on {self.svc.devmode.host}", "_couchmix-dev._tcp",
                                              str(e["port"]), f"user={self.svc.devmode.user}", "v=1"])
        self.assertTrue(self.c.call("devmode")["devmode"]["enroll"]["advertised"])
        fp = devhelper.parse_key(ECDSA).fingerprint()
        first, r, waiting = self.send_key(e["port"], {"code": e["code"][:3] + " " + e["code"][3:], "key": ECDSA + "\n"})
        self.assertEqual(first, {"ok": True, "pending": True, "fingerprint": fp})
        self.assertEqual(waiting["enroll"]["pending"], {"fingerprint": fp, "comment": "me@mac", "peer": "127.0.0.1"})
        self.assertEqual(waiting["keys"], 0, "not added before Add key")
        self.assertEqual(r, {"ok": True, "user": self.svc.devmode.user, "host": self.svc.devmode.host,
                             "fingerprint": fp, "added": True})
        with open(self.keys) as f:
            self.assertEqual(f.read(), ECDSA + "\n")
        d = self.dev(lambda d: d["enroll"] and d["enroll"]["ended"] == "enrolled")
        self.assertEqual((d["enroll"]["code"], d["enroll"]["key"]["fingerprint"], d["keys"]), (None, fp, 1))
        self.assertFalse(d["enroll"]["advertised"], "the record's withdrawn")
        with self.assertRaises(OSError):
            self.send(e["port"], {"code": e["code"], "key": ED})  # nobody's listening
        self.assertNotIn(e["code"], self.logged_text(), "the code is never logged")
        self.assertTrue(self.c.call("devmode_enroll", stop=True)["ok"])
        self.assertIsNone(self.dev(lambda d: d["enroll"] is None)["enroll"])

    def test_wrong_codes_then_a_new_one_then_the_end(self):
        self.start()
        self.turn_on()
        e = self.enroll()
        codes = [e["code"]]
        wrong = lambda: f"{(int(codes[-1]) + 1) % 1_000_000:06d}"  # noqa: E731
        for n in range(devmode.CODES_MAX):
            for left in (2, 1, 0):
                time.sleep(0.06)
                r = self.send(e["port"], {"code": wrong(), "key": ED})
                self.assertEqual(r, {"ok": False, "error": "wrong_code", "tries_left": left})
            if n < devmode.CODES_MAX - 1:
                d = self.c.call("devmode")["devmode"]
                self.assertNotIn(d["enroll"]["code"], codes, "a new code on the screen")
                self.assertEqual(d["enroll"]["tries_left"], 3)
                codes.append(d["enroll"]["code"])
        d = self.dev(lambda d: d["enroll"]["ended"] == "too_many")
        self.assertIsNone(d["enroll"]["code"])
        self.assertFalse(os.path.exists(self.keys))
        self.assertEqual(len(self.logged("devmode_enroll_try")), 3 * devmode.CODES_MAX)

    def test_a_bad_key_with_the_right_code_isnt_a_try(self):
        self.start()
        self.turn_on()
        e = self.enroll()
        wrong = f"{(int(e['code']) + 1) % 1_000_000:06d}"
        for bad in ('command="sh" ' + ED, "ssh-dss AAAAB3NzaC1kc3MAAACBAP", "hello", ED.replace("A", "!", 1)):
            time.sleep(0.06)
            r = self.send(e["port"], {"code": e["code"], "key": bad})
            self.assertEqual(r["error"], "bad_key", bad)
            time.sleep(0.06)
            r_wrong = self.send(e["port"], {"code": wrong, "key": bad})
            self.assertEqual(r_wrong["error"], "bad_key", "bad key checked before code: no code oracle")
        time.sleep(0.06)
        self.assertEqual(self.send(e["port"], {"code": e["code"]})["error"], "bad_request")
        time.sleep(0.06)
        self.assertEqual(self.send(e["port"], None, raw=b"\x00\xff garbage\n")["error"], "bad_request")
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["enroll"]["code"], d["enroll"]["tries_left"]), (e["code"], 3))
        self.assertFalse(os.path.exists(self.keys))
        time.sleep(0.06)
        self.assertTrue(self.send_key(e["port"], {"code": e["code"], "key": RSA})[1]["ok"])

    def test_one_try_a_moment(self):
        self.patch(devmode, "TRY_GAP_S", 0.5)
        self.start()
        self.turn_on()
        e = self.enroll()
        self.assertEqual(self.send(e["port"], {"code": "000000x", "key": ED})["error"], "wrong_code")
        self.assertEqual(self.send(e["port"], {"code": e["code"], "key": ED}), {"ok": False, "error": "slow_down"})
        self.assertEqual(self.c.call("devmode")["devmode"]["enroll"]["tries_left"], 2, "not counted")
        time.sleep(0.55)
        self.assertTrue(self.send_key(e["port"], {"code": e["code"], "key": ED})[1]["ok"])

    def test_tries_are_everyones(self):
        """One gap and one count for every address: more addresses don't
        buy more guesses (a host on the network can use them up instead,
        and Add a key on the TV starts again)."""
        if not socket.has_dualstack_ipv6():
            self.skipTest("no IPv6 loopback to try from")
        self.patch(devmode, "TRY_GAP_S", 0.5)
        self.start()
        self.turn_on()
        e = self.enroll()
        self.assertEqual(self.send(e["port"], {"code": "000000x", "key": ED})["error"], "wrong_code")
        self.assertEqual(self.send(e["port"], {"code": e["code"], "key": ED}, host="::1")["error"], "slow_down")

    def test_the_code_runs_out(self):
        self.patch(devmode, "CODE_S", 0.4)
        self.start()
        self.turn_on()
        e = self.enroll()
        d = self.dev(lambda d: d["enroll"]["ended"] == "expired", timeout=3)
        self.assertIsNone(d["enroll"]["code"])
        with self.assertRaises(OSError):
            self.send(e["port"], {"code": e["code"], "key": ED})
        e2 = self.enroll()
        self.assertIsNone(e2["ended"])

    def test_code_timer_does_not_cut_short_tv_confirmation(self):
        """Once a valid code puts a key on the TV (pending), the initial
        CODE_S timer expiring must not abort confirmation before CONFIRM_S."""
        self.patch(devmode, "CODE_S", 0.35)
        self.patch(devmode, "CONFIRM_S", 5.0)
        self.start()
        self.turn_on()
        e = self.enroll()
        with socket.create_connection(("127.0.0.1", e["port"]), timeout=3) as s:
            s.sendall((json.dumps({"code": e["code"], "key": ED}) + "\n").encode())
            f = s.makefile("rb")
            first = json.loads(f.readline())
            self.assertTrue(first["pending"])
            self.dev(lambda d: d["enroll"]["pending"] is not None)
            time.sleep(0.55)  # past CODE_S while still waiting on the TV
            d_mid = self.c.call("devmode")["devmode"]
            self.assertIsNotNone(d_mid["enroll"]["pending"], "still pending on the TV past CODE_S")
            self.assertIsNone(d_mid["enroll"]["ended"])
            self.assertTrue(self.c.call("devmode_enroll", accept=True)["ok"])
            last = json.loads(f.readline())
        self.assertTrue(last["ok"], last)
        self.assertTrue(os.path.exists(self.keys))

    def test_slow_long_and_crowding_clients(self):
        self.patch(devmode, "CONN_S", 0.3)
        self.start()
        self.turn_on()
        e = self.enroll()
        # Silent: dropped after CONN_S.
        s = socket.create_connection(("127.0.0.1", e["port"]))
        s.settimeout(2)
        self.assertEqual(s.recv(100), b"")
        s.close()
        # Too long without a line.
        with socket.create_connection(("127.0.0.1", e["port"]), timeout=2) as s:
            try:
                s.sendall(b"x" * (devmode.LINE_MAX + 10))
            except OSError:
                pass
            got = s.makefile("rb").readline()
        self.assertEqual(json.loads(got)["error"], "bad_request")
        # Four at once, and a fifth is told it's busy.
        idle = [socket.create_connection(("127.0.0.1", e["port"])) for _ in range(devmode.CONNS_MAX)]
        time.sleep(0.05)
        self.assertEqual(self.send(e["port"], None, raw=b""), {"ok": False, "error": "busy"})
        for s in idle:
            s.close()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["enroll"]["code"], d["enroll"]["tries_left"]), (e["code"], 3))

    def test_a_key_the_tv_doesnt_add(self):
        """Someone on the network answered couchmix-dev's mDNS question,
        took the code, and sent it with a key of their own: the TV shows
        that key's fingerprint, not the developer's, and Don't add ends it
        with nothing written."""
        self.start()
        self.turn_on()
        e = self.enroll()
        theirs = devhelper.parse_key(RSA).fingerprint()
        first, last, waiting = self.send_key(e["port"], {"code": e["code"], "key": RSA}, accept=False)
        self.assertEqual(waiting["enroll"]["pending"]["fingerprint"], theirs)
        self.assertNotEqual(theirs, devhelper.parse_key(ED).fingerprint())
        self.assertEqual(last, {"ok": False, "error": "declined"})
        self.assertFalse(os.path.exists(self.keys))
        d = self.dev(lambda d: d["enroll"] and d["enroll"]["ended"] == "declined")
        self.assertIsNone(d["enroll"]["code"], "the code's spent: whoever sent it knew it")
        with self.assertRaises(OSError):
            self.send(e["port"], {"code": e["code"], "key": ED})
        self.assertEqual(self.c.call("devmode_enroll", accept=True)["error"], "not_pending")

    def test_one_key_on_the_tv_at_a_time(self):
        self.start()
        self.turn_on()
        e = self.enroll()
        with socket.create_connection(("127.0.0.1", e["port"]), timeout=5) as s:
            s.sendall((json.dumps({"code": e["code"], "key": ED}) + "\n").encode())
            f = s.makefile("rb")
            self.assertTrue(json.loads(f.readline())["pending"])
            time.sleep(0.06)
            self.assertEqual(self.send(e["port"], {"code": e["code"], "key": RSA}), {"ok": False, "error": "busy"})
            self.assertTrue(self.c.call("devmode_enroll", accept=True)["ok"])
            self.assertTrue(json.loads(f.readline())["ok"])
        with open(self.keys) as f:
            self.assertEqual(f.read(), ED + "\n")

    def test_the_tv_waits_only_so_long(self):
        self.patch(devmode, "CONFIRM_S", 0.3)
        self.start()
        self.turn_on()
        e = self.enroll()
        first, last, _ = self.send_key(e["port"], {"code": e["code"], "key": ED}, accept=None)
        self.assertEqual(last, {"ok": False, "error": "declined"})
        self.assertEqual(self.dev(lambda d: d["enroll"] and d["enroll"]["ended"])["enroll"]["ended"], "declined")
        self.assertFalse(os.path.exists(self.keys))

    def test_leaving_the_screen_adds_nothing(self):
        self.start()
        self.turn_on()
        e = self.enroll()
        with socket.create_connection(("127.0.0.1", e["port"]), timeout=5) as s:
            s.sendall((json.dumps({"code": e["code"], "key": ED}) + "\n").encode())
            f = s.makefile("rb")
            self.assertTrue(json.loads(f.readline())["pending"])
            self.assertTrue(self.c.call("devmode_enroll", stop=True)["ok"])
            self.assertEqual(json.loads(f.readline()), {"ok": False, "error": "declined"})
        self.assertFalse(os.path.exists(self.keys))

    def test_off_ends_it(self):
        self.start()
        self.turn_on()
        e = self.enroll()
        self.c.call("devmode", on=False)
        d = self.dev(lambda d: not d["on"] and not d["busy"])
        self.assertIsNone(d["enroll"])
        with self.assertRaises(OSError):
            self.send(e["port"], {"code": e["code"], "key": ED})

    def test_a_port_in_use(self):
        if socket.has_dualstack_ipv6():  # as the listener binds
            taken = socket.create_server(("", 0), family=socket.AF_INET6, dualstack_ipv6=True)
        else:
            taken = socket.create_server(("", 0))
        self.addCleanup(taken.close)
        self.start()
        self.svc.devmode.enroller.want_port = taken.getsockname()[1]
        self.turn_on()
        r = self.c.call("devmode_enroll", start=True)
        self.assertEqual(r, {"ok": False, "error": "port_busy", "reply_to": "devmode_enroll"})
        self.assertEqual(self.c.call("devmode")["devmode"]["enroll"]["ended"], "error")


class Nearby(unittest.TestCase):
    """Only a computer on the console's own network gets a try."""

    def test_private_link_local_and_loopback(self):
        for a in ("192.168.86.20", "10.1.2.3", "172.18.0.4", "127.0.0.1", "::1", "fe80::1c2b:3aff:fe00:1%wlan0",
                  "fd64:cfe8:d039:46d6::5", "::ffff:192.168.1.5", "169.254.10.20"):
            self.assertTrue(devmode.nearby(a), a)
        for a in ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8", "not an address"):
            self.assertFalse(devmode.nearby(a), a)

    def test_not_what_python_calls_private_but_is_the_internet(self):
        """ipaddress's is_private takes these; Teredo and 6to4 addresses
        are real ones on the internet, reached through relays."""
        for a in ("2001:0:4136:e378:8000:63bf:3fff:fdd2", "2002:c000:204::1", "2001:db8::1", "2001:2::1",
                  "64:ff9b:1::1", "100::1", "198.18.0.5", "192.0.2.1", "203.0.113.5", "240.0.0.1",
                  "::ffff:198.18.0.1", "100.64.1.1"):
            self.assertFalse(devmode.nearby(a), a)

    def test_a_network_the_console_is_on(self):
        tmp = tempfile.mkdtemp(prefix="m20-net-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "if_inet6")
        with open(path, "w") as f:
            f.write("00000000000000000000000000000001 01 80 10 80       lo\n"
                    "26010a0b0c0d0e0f0211223344556677 03 40 00 00    wlan0\n"
                    "fe800000000000000211223344556677 03 40 20 80    wlan0\n")

        def ip(args, **kw):
            return subprocess.CompletedProcess(args, 0, "3: wlan0    inet 81.2.69.40/24 brd 81.2.69.255 scope "
                                                        "global dynamic wlan0\\       valid_lft 86017sec\n", "")
        nets = devmode.local_networks(path, ip)
        for a in ("2601:a0b:c0d:e0f::99", "81.2.69.7"):
            self.assertFalse(devmode.nearby(a), a)
            self.assertTrue(devmode.nearby(a, nets), a)
        for a in ("2601:a0b:c0d:e10::99", "81.2.70.7"):
            self.assertFalse(devmode.nearby(a, nets), a)
        self.assertEqual(devmode.local_networks(os.path.join(tmp, "none"), lambda *a, **k: (_ for _ in ()).throw(
            FileNotFoundError("ip"))), [])


if __name__ == "__main__":
    unittest.main()
