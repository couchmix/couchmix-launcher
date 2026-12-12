#!/usr/bin/env python3
"""Developer mode in couchmix-system (devmode.py), over its
socket as the launcher uses it, with the real root helper's logic
(devhelper.py) behind a pretend systemctl over a pretend root: on and off,
the state the launcher draws, and pairing over real TCP as couchmix-dev
pair does it (the code from the spec's test vector, the commitment, the
prompt on the TV and its answer, pair_wait before and after it, every
error, one prompt at a time, prompts running out, the rest after too many
misses, the listener following developer mode and the mDNS record's
state following both), and a console setup.sh set up, which keeps its
keys and can't be turned off.

Standard library only:

  python3 -m unittest tests.test_devmode      (from system/)
"""

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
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
sys.path.insert(0, str(Path(HERE).parents[1] / "console" / "supervisor"))

from dev_credentials import authorized  # noqa: E402
from couchmix_system import devhelper, devmode  # noqa: E402
from test_devhelper import ECDSA, ED, RSA, Run, line  # noqa: E402
from test_service import CONSOLE_ID, Base  # noqa: E402

HOST_KEY = line(b"ssh-ed25519", bytes(range(100, 132)), comment="root@couchmix")
NC = b"\x01" * 32  # the computer's nonce, and ...
NS = b"\x02" * 32  # ... the console's, as in the spec's test vector


def blob(keyline):
    return base64.b64decode(keyline.split()[1])


def their_code(client_key, host_key, cid, nc, ns):
    """The code as the computer works it out, written out again here from
    the spec rather than taken from devmode.py."""
    def lp(b):
        return len(b).to_bytes(4, "big") + b
    d = hashlib.sha256(b"couchmix-pair-v1\0" + lp(blob(client_key)) + lp(blob(host_key)) + lp(cid.encode())
                       + lp(nc) + lp(ns)).digest()
    return "%06d" % (int.from_bytes(d[:8], "big") % 1_000_000)


def their_commit(nc):
    return hashlib.sha256(b"couchmix-pair-commit\0" + nc).hexdigest()


SECRET = bytes(range(32))  # the card's, as prepare-card would make it at random


def their_card_id(secret):
    return hashlib.sha256(secret).hexdigest()[:16]


def their_mac(secret, nc, ns, cid, host_key, user):
    """The card's mac as the computer checks it, written out again here
    from the spec rather than taken from devmode.py."""
    msg = f"couchmix-card-v1\n{nc}\n{ns}\n{cid}\n{host_key}\n{user}".encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def their_ack(secret, ns):
    return hmac.new(secret, f"couchmix-card-ack-v1\n{ns}".encode(), hashlib.sha256).hexdigest()


class Computer:
    """couchmix-dev pair's side of one connection: a line out, a line back."""

    def __init__(self, port, host="127.0.0.1"):
        self.s = socket.create_connection((host, port), timeout=5)
        self.f = self.s.makefile("rb")

    def ask(self, msg, raw=None):
        self.s.sendall(raw if raw is not None else (json.dumps(msg) + "\n").encode())
        return self.reply()

    def reply(self):
        got = self.f.readline()
        return json.loads(got) if got else None

    def close(self):
        self.f.close()
        self.s.close()


class TheCode(unittest.TestCase):
    """The spec's test vector: both ends have to make the same six digits."""

    def test_the_vector(self):
        self.assertEqual(devmode.commit(NC), "55c3d9def0d8dde53aea257848003c0a8cef73b18d27ec6c6c14106312e0b7a4")
        self.assertEqual(devmode.pair_code(bytes(range(51)), bytes(range(100, 151)), "21a43c32dcb2", NC, NS),
                         "410411")
        self.assertEqual(devmode.pair_code(bytes(range(51)), bytes(range(100, 151)), "21a43c32dcb2", NC, NS,
                                           "development"), "184940")

    def test_the_tests_own_copy_agrees(self):
        self.assertEqual(their_commit(NC), devmode.commit(NC))
        self.assertEqual(devmode.pair_code(blob(ED), blob(HOST_KEY), CONSOLE_ID, NC, NS),
                         their_code(ED, HOST_KEY, CONSOLE_ID, NC, NS))

    def test_everything_counts(self):
        base = devmode.pair_code(blob(ED), blob(HOST_KEY), CONSOLE_ID, NC, NS)
        for other in (devmode.pair_code(blob(RSA), blob(HOST_KEY), CONSOLE_ID, NC, NS),
                      devmode.pair_code(blob(ED), blob(ED), CONSOLE_ID, NC, NS),
                      devmode.pair_code(blob(ED), blob(HOST_KEY), "000000000000", NC, NS),
                      devmode.pair_code(blob(ED), blob(HOST_KEY), CONSOLE_ID, NS, NS),
                      devmode.pair_code(blob(ED), blob(HOST_KEY), CONSOLE_ID, NC, NC)):
            self.assertNotEqual(other, base)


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
        self.host_key = os.path.join(self.tmp, "ssh_host_ed25519_key.pub")
        with open(self.host_key, "w") as f:
            f.write(HOST_KEY + "\n")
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
        a.devmode_host_key = self.host_key
        a.devmode_groups = []  # whoever runs the tests isn't the console's user in the sudo group
        return a

    def start(self, *a, **kw):
        kw.setdefault("sup_state", "idle")
        c = super().start(*a, **kw)
        self.svc.devmode.pairer.nonce = lambda n: NS[:n]
        return c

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
        return self.dev(lambda d: d["on"] and d["busy"] is None and d["pair"]["listening"])

    def port(self):
        return self.svc.devmode.pairer.port

    def hello(self, key=ED, nc=NC, name="Chris's Mac", **extra):
        """Messages 1 and 2: (the connection, the reply)."""
        pc = Computer(self.port())
        msg = {"pair": 1, "key": key, "commit": their_commit(nc), **({"name": name} if name is not None else {}),
               **extra}
        return pc, pc.ask(msg)

    def pair(self, key=ED, nc=NC, name="Chris's Mac", **extra):
        """Messages 1 to 4: (the connection, the hello's reply, the reveal's)."""
        pc, hello = self.hello(key, nc, name, **extra)
        self.assertTrue(hello["ok"], hello)
        return pc, hello, pc.ask({"reveal": nc.hex()})

    def wait_on(self, session):
        """pair_wait on a connection of its own: the connection, to read
        its answer from when it comes."""
        pc = Computer(self.port())
        pc.s.sendall((json.dumps({"pair_wait": session}) + "\n").encode())
        return pc

    def pending(self):
        return self.dev(lambda d: d["pair"]["pending"])["pair"]["pending"]

    def card_path(self):
        return os.path.join(self.home, ".config", "couchmix", "dev-card-secret")

    def put_card(self, secret=SECRET, text=None):
        """The secret where the helper leaves it at boot."""
        os.makedirs(os.path.dirname(self.card_path()), exist_ok=True)
        with open(self.card_path(), "w") as f:
            f.write(secret.hex() + "\n" if text is None else text)
        os.chmod(self.card_path(), 0o600)

    def card(self, secret=SECRET, nc=NC, name="Chris's Mac", **extra):
        """The card's messages 1 and 2: (the connection, the reply)."""
        pc = Computer(self.port())
        msg = {"card": 1, "card_id": their_card_id(secret), "nonce": nc.hex(),
               **({"name": name} if name is not None else {}), **extra}
        return pc, pc.ask(msg)

    def logged_text(self):
        self.svc.log_f.flush()
        with open(os.path.join(self.tmp, "system.jsonl")) as f:
            return f.read()

    def gap(self):
        time.sleep(devmode.TRY_GAP_S + 0.02)

    def eventually_listening(self, want):
        return self.eventually(lambda: self.svc.devmode.listening == want) or self.svc.devmode.listening == want


class OnAndOff(DevBase):
    def test_the_state_before_anything(self):
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["available"], d["on"], d["locked"], d["busy"], d["keys"]), (True, False, None, None, 0))
        self.assertEqual(d["pair"], {"listening": False, "port": 0, "error": None, "pending": None, "last": None})
        self.assertEqual(d["user"], self.svc.devmode.user)
        self.assertEqual(self.announcer.updates, [(CONSOLE_ID, "off")])

    def test_on_then_off(self):
        """On from the TV is developer mode alone: SSH, never sudo."""
        self.start()
        d = self.turn_on()
        self.assertEqual((d["how"], d["ssh"], d["extras"], d["error"], d["system"], d["system_how"]),
                         ("ui", "active", "none", None, False, None))
        self.assertEqual(self.units, ["couchmix-devmode@on.service"])
        self.assertTrue(os.path.exists(self.paths.sshd_conf))
        self.assertFalse(os.path.exists(self.paths.sudoers), "no sudo from anything polkit starts")
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        self.assertTrue(self.c.call("devmode", on=False)["ok"])
        d = self.dev(lambda d: not d["on"] and d["busy"] is None)
        self.assertEqual((d["ssh"], d["keys"], d["error"]), ("inactive", 0, None))
        self.assertFalse(os.path.exists(self.keys), "the keys go first")
        self.assertFalse(os.path.exists(self.paths.sudoers) or os.path.exists(self.paths.sshd_conf))
        self.assertEqual(self.units, ["couchmix-devmode@on.service", "couchmix-devmode@off.service"])

    def test_on_by_default(self):
        """A console from the image turned it on at its first boot
        (devhelper's boot verb): the state says how."""
        os.makedirs(os.path.dirname(self.paths.state))
        with open(self.paths.state, "w") as f:
            json.dump({"on": True, "how": "default", "extras": {"state": "none"}}, f)
        self.ssh = "active"
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["on"], d["how"], d["extras"]), (True, "default", "none"))
        self.assertTrue(self.eventually_listening(True), "listening from the start")
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "dev")))

    def test_a_job_that_fails_says_so(self):
        self.start()
        self.unit_rc["on"] = 1
        self.c.call("devmode", on=True)
        d = self.dev(lambda d: d["busy"] is None and d["error"])
        self.assertEqual((d["error"], d["on"], d["pair"]["listening"]), ("failed", False, False))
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
        # It listens, and a computer can still pair there.
        self.assertTrue(self.eventually_listening(True))
        pc, _, r = self.pair()
        self.assertTrue(r["pending"], r)
        self.assertTrue(self.c.call("devmode_pair", accept=True)["ok"])
        self.assertTrue(pc.ask({"pair_wait": r["session"]})["added"])
        pc.close()
        self.assertEqual(devhelper.count_keys(self.keys), 2)

    def test_marked_after_it_was_on_it_still_wont_go_off(self):
        self.start()
        self.turn_on()
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        os.makedirs(os.path.dirname(self.paths.marker), exist_ok=True)
        open(self.paths.marker, "w").close()
        self.assertEqual(self.c.call("devmode", on=False)["error"], "locked")
        self.assertTrue(os.path.exists(self.keys))
        self.assertTrue(os.path.exists(self.paths.sshd_conf))
        self.assertTrue(self.c.call("devmode")["devmode"]["system"], "its user can sudo anyway")
        self.assertNotIn("couchmix-devmode@off.service", self.units)
        self.assertTrue(self.svc.devmode.listening)


class SystemAccess(DevBase):
    """System access (sudo, the bench's extras) as the helper's state has
    it: from the card or setup.sh."""

    def state_file(self, **s):
        os.makedirs(os.path.dirname(self.paths.state), exist_ok=True)
        with open(self.paths.state, "w") as f:
            json.dump(s, f)

    def test_from_the_card(self):
        self.state_file(on=True, how="boot", system=True, system_how="card",
                        extras={"state": "installed", "dry_run": True})
        self.ssh = "active"
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["on"], d["system"], d["system_how"], d["extras"]), (True, True, "card", "installed"))

    def test_developer_mode_alone(self):
        self.state_file(on=True, how="default", system=False, extras={"state": "none"})
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["on"], d["system"], d["system_how"]), (True, False, None))

    def test_off_is_off(self):
        self.state_file(on=False, system=True, system_how="card")
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["on"], d["system"], d["system_how"]), (False, False, None))

    def test_a_setup_sh_console_has_it(self):
        os.makedirs(os.path.dirname(self.paths.marker))
        open(self.paths.marker, "w").close()
        self.start()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual((d["locked"], d["system"], d["system_how"]), ("setup.sh", True, "setup.sh"))


class CardPairing(DevBase):
    """couchmix prepare-card's secret: the computer and the console prove
    it to each other, and no prompt goes up on the TV, only a toast."""

    def setUp(self):
        super().setUp()
        self.synced = os.path.join(self.tmp, "synchronized")
        self.patch(devmode, "SYNCED", self.synced)

    def test_the_whole_exchange(self):
        self.put_card()
        self.start()
        self.turn_on()
        pc, r = self.card()
        hk, user = HOST_KEY.rsplit(" ", 1)[0], self.svc.devmode.user
        self.assertEqual(r, {"ok": True, "id": CONSOLE_ID, "host_key": hk, "user": user, "nonce": NS.hex(),
                             "mac": their_mac(SECRET, NC.hex(), NS.hex(), CONSOLE_ID, hk, user)})
        self.assertTrue(os.path.exists(self.card_path()), "not spent before the computer's ack")
        self.assertEqual(pc.ask({"card_ack": their_ack(SECRET, NS.hex())}), {"ok": True})
        self.assertIsNone(pc.reply(), "and that's the end of the connection")
        pc.close()
        self.assertFalse(os.path.exists(self.card_path()), "spent")
        d = self.dev(lambda d: (d["pair"]["last"] or {}).get("result") == "card")
        self.assertEqual(d["pair"]["last"], {"result": "card", "fingerprint": "", "comment": "",
                                             "name": "Chris's Mac", "added": True, "n": 1})
        self.assertIsNone(d["pair"]["pending"], "nothing asked on the TV")
        # Once is all: the card's spent.
        pc, r = self.card()
        self.assertEqual(r, {"ok": False, "error": "no_card"})
        pc.close()
        text = self.logged_text()
        self.assertNotIn(SECRET.hex(), text)
        self.assertNotIn(their_ack(SECRET, NS.hex()), text)

    def test_the_tests_own_copy_agrees(self):
        self.assertEqual(devmode.card_id(SECRET), their_card_id(SECRET))
        self.assertEqual(devmode.card_mac(SECRET, "a", "b", "c", "d", "e"), their_mac(SECRET, "a", "b", "c", "d", "e"))
        self.assertEqual(devmode.card_ack(SECRET, "b"), their_ack(SECRET, "b"))

    def test_a_wrong_card_and_no_card_say_the_same(self):
        self.start()
        self.turn_on()
        pc, none = self.card()
        pc.close()
        self.put_card()
        pc, wrong = self.card(secret=b"\x09" * 32)
        pc.close()
        self.assertEqual(none, {"ok": False, "error": "no_card"})
        self.assertEqual(wrong, none)
        self.assertTrue(os.path.exists(self.card_path()), "a wrong id costs the card nothing")

    def test_a_wrong_ack_leaves_the_card(self):
        """Whatever's in between saw the id: it mustn't be able to spend
        the card with an ack of its own."""
        self.put_card()
        self.start()
        self.turn_on()
        pc, r = self.card()
        self.assertTrue(r["ok"])
        self.assertEqual(pc.ask({"card_ack": their_ack(b"\x09" * 32, NS.hex())}), {"ok": False, "error": "bad_ack"})
        pc.close()
        for bad in ({"card_ack": 5}, {"card_ack": their_ack(SECRET, NS.hex()).upper()}, {"reveal": NC.hex()}):
            pc, r = self.card()
            self.assertTrue(r["ok"])
            self.assertFalse(pc.ask(bad)["ok"], bad)
            pc.close()
        self.assertTrue(os.path.exists(self.card_path()))
        self.assertIsNone(self.c.call("devmode")["devmode"]["pair"]["last"])

    def test_bad_requests(self):
        self.put_card()
        self.start()
        self.turn_on()
        good = {"card": 1, "card_id": their_card_id(SECRET), "nonce": NC.hex()}
        for bad in ({**good, "card": 2}, {**good, "card": True}, {**good, "card_id": their_card_id(SECRET).upper()},
                    {**good, "card_id": their_card_id(SECRET)[:15]}, {**good, "card_id": 5},
                    {**good, "nonce": "ab" * 31}, {**good, "nonce": "AB" * 32},
                    {k: good[k] for k in ("card", "card_id")}, {**good, "name": 7},
                    {"card_ack": their_ack(SECRET, NS.hex())}):
            pc = Computer(self.port())
            self.assertEqual(pc.ask(bad), {"ok": False, "error": "bad_request"}, bad)
            pc.close()
        self.assertTrue(os.path.exists(self.card_path()))

    def test_a_card_that_isnt_one(self):
        self.start()
        self.turn_on()
        for text in ("AB" * 32 + "\n", "ab" * 31, "not a secret", ""):
            self.put_card(text=text)
            pc, r = self.card()
            self.assertEqual(r, {"ok": False, "error": "no_card"}, text)
            pc.close()
            self.assertFalse(os.path.exists(self.card_path()), "removed")
        target = os.path.join(self.tmp, "elsewhere")
        with open(target, "w") as f:
            f.write(SECRET.hex() + "\n")
        os.symlink(target, self.card_path())
        pc, r = self.card()
        self.assertEqual(r, {"ok": False, "error": "no_card"}, "a link isn't followed")
        pc.close()

    def test_not_while_off(self):
        """Off, nobody listens; and going off spends the card."""
        self.put_card()
        self.start()
        self.assertEqual(self.svc.devmode.refusal(), "not_on")
        self.turn_on()
        self.assertTrue(self.c.call("devmode", on=False)["ok"])
        self.dev(lambda d: not d["on"] and not d["busy"])
        self.assertFalse(os.path.exists(self.card_path()))

    def test_no_prompt_limits(self):
        """No prompt goes up, so a prompt on the TV, a cooldown or the
        first-time setup holds nothing up; nor does it count as a try."""
        self.put_card()
        self.start()
        self.turn_on()
        self.assertTrue(self.c.call("setup", run=True)["ok"])
        pp, _, r = self.pair()
        self.assertTrue(r["pending"])
        self.svc.devmode.pairer.cooldown_until = time.monotonic() + 60
        pc, r = self.card(name=None)
        self.assertTrue(r["ok"], r)
        self.assertEqual(pc.ask({"card_ack": their_ack(SECRET, NS.hex())}), {"ok": True})
        pc.close()
        d = self.dev(lambda d: (d["pair"]["last"] or {}).get("result") == "card")
        self.assertEqual((d["pair"]["last"]["name"], d["pair"]["pending"]["name"]), ("", "Chris's Mac"))
        pp.close()

    def test_a_new_card_meanwhile_isnt_spent(self):
        self.put_card()
        self.start()
        self.turn_on()
        pc, r = self.card()
        self.put_card(secret=b"\x09" * 32)  # the card went back in with a fresh secret, and a boot
        self.assertEqual(pc.ask({"card_ack": their_ack(SECRET, NS.hex())}), {"ok": True})
        pc.close()
        with open(self.card_path()) as f:
            self.assertEqual(f.read(), (b"\x09" * 32).hex() + "\n")

    def test_thirty_days_from_when_the_clock_was_the_networks(self):
        """A first boot's clock is the image's: the card's age counts from
        the first look with the network's time, not from the file's."""
        self.put_card()
        old = time.time() - 400 * 86400
        os.utime(self.card_path(), (old, old))  # written under the image's clock
        self.start()
        self.turn_on()
        card = self.svc.devmode.card
        now = [time.time()]
        card.wall = lambda: now[0]
        self.assertIsNotNone(card.secret(), "the clock isn't the network's yet: in date")
        self.assertFalse(os.path.exists(card.since_path))
        open(self.synced, "w").close()
        self.assertIsNotNone(card.secret(), "first seen now")
        with open(card.since_path) as f:
            self.assertEqual(json.load(f), {"id": their_card_id(SECRET), "since": now[0]})
        self.assertEqual(os.stat(card.since_path).st_mode & 0o777, 0o600)
        now[0] += devmode.CARD_MAX_S - 60
        pc, r = self.card()
        self.assertTrue(r["ok"], "29 days and change")
        pc.close()
        now[0] += 120
        pc, r = self.card()
        self.assertEqual(r, {"ok": False, "error": "no_card"})
        pc.close()
        self.assertFalse(os.path.exists(self.card_path()) or os.path.exists(card.since_path), "removed")
        self.assertEqual(self.logged("devmode_card_removed")[-1]["why"], "expired")

    def test_out_of_date_goes_without_anyone_asking(self):
        self.patch(devmode, "CARD_CHECK_S", 0.1)
        self.put_card()
        open(self.synced, "w").close()
        self.start()
        self.assertTrue(self.eventually(lambda: os.path.exists(self.svc.devmode.card.since_path)))
        self.svc.devmode.card.wall = lambda: time.time() + devmode.CARD_MAX_S + 1
        self.assertTrue(self.eventually(lambda: not os.path.exists(self.card_path())))

    def test_another_cards_since_or_a_clock_gone_back_starts_again(self):
        self.put_card()
        open(self.synced, "w").close()
        self.start()
        card = self.svc.devmode.card
        for rec in ({"id": "0" * 16, "since": 0}, {"id": their_card_id(SECRET), "since": time.time() + 9 * 86400},
                    "not json"):
            with open(card.since_path, "w") as f:
                f.write(rec if isinstance(rec, str) else json.dumps(rec))
            self.assertIsNotNone(card.secret(), rec)
            with open(card.since_path) as f:
                self.assertAlmostEqual(json.load(f)["since"], time.time(), delta=5)

    def test_surrogate_card_ack_is_bad_ack_and_keeps_service_alive(self):
        self.put_card()
        self.start()
        self.turn_on()
        pc, r = self.card()
        self.assertTrue(r["ok"])
        self.assertEqual(pc.ask(None, raw=b'{"card_ack": "\\ud800"}\n'), {"ok": False, "error": "bad_ack"})
        pc.close()
        # Service is still alive and the card secret is still intact.
        pc, r = self.card()
        self.assertTrue(r["ok"])
        self.assertEqual(pc.ask({"card_ack": their_ack(SECRET, NS.hex())}), {"ok": True})
        pc.close()

    def test_concurrent_card_ack_emits_only_one_toast(self):
        self.put_card()
        self.start()
        self.turn_on()
        pc1, r1 = self.card(name="Mac 1")
        pc2, r2 = self.card(name="Mac 2")
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertEqual(pc1.ask({"card_ack": their_ack(SECRET, NS.hex())}), {"ok": True})
        self.assertEqual(pc2.ask({"card_ack": their_ack(SECRET, NS.hex())}), {"ok": False, "error": "no_card"})
        pc1.close()
        pc2.close()
        d = self.c.call("devmode")["devmode"]
        self.assertEqual(d["pair"]["last"]["n"], 1)
        self.assertEqual(d["pair"]["last"]["name"], "Mac 1")

    def test_late_boot_state_file_is_picked_up(self):
        self.patch(devmode, "STATE_CHECK_S", 0.05)
        self.start()
        self.assertFalse(self.svc.devmode.listening)
        os.makedirs(os.path.dirname(self.paths.state), exist_ok=True)
        with open(self.paths.state, "w") as f:
            json.dump({"on": True, "how": "default", "system": False, "extras": {"state": "none"}}, f)
        self.assertTrue(self.eventually(lambda: self.svc.devmode.listening))
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "dev")))


class Listening(DevBase):
    """The listener (and the record's dev) follows developer mode."""

    def test_on_off_and_on_again(self):
        self.start()
        self.assertFalse(self.svc.devmode.listening)
        self.assertEqual(self.svc.devmode.refusal(), "not_on", "and it wouldn't take one anyway")
        d = self.turn_on()
        port = d["pair"]["port"]
        self.assertNotEqual(port, 0, "the port it got")
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "dev")))
        pc, hello = self.hello()
        self.assertTrue(hello["ok"])
        pc.close()
        self.c.call("devmode", on=False)
        self.assertFalse(self.svc.devmode.listening, "closed as off starts, before the helper runs")
        d = self.dev(lambda d: not d["on"] and not d["busy"])
        self.assertEqual(d["pair"]["listening"], False)
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "off")))
        with self.assertRaises(OSError):
            Computer(port)  # nobody's listening
        self.turn_on()
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "dev")))
        states = [s for _, s in self.announcer.updates]
        self.assertEqual(states, ["off", "dev", "off", "dev"])

    def test_off_declines_whats_on_the_tv(self):
        self.start()
        self.turn_on()
        pc, _, r = self.pair()
        waiter = self.wait_on(r["session"])
        time.sleep(0.2)  # its pair_wait read
        self.c.call("devmode", on=False)
        self.assertEqual(waiter.reply(), {"ok": False, "error": "declined"})
        d = self.dev(lambda d: not d["on"] and not d["busy"])
        self.assertIsNone(d["pair"]["pending"])
        self.assertEqual(d["pair"]["last"]["result"], "declined")
        self.assertFalse(os.path.exists(self.keys))
        pc.close()
        waiter.close()

    def test_pairing_during_the_setup(self):
        """The first-time setup's marker: the record says setup while
        developer mode is off, and dev while a computer can pair, which it
        can mid-setup: the prompt goes over the setup's screens."""
        self.start()
        self.assertTrue(self.c.call("setup", run=True)["ok"])
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "setup")))
        self.turn_on()
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "dev")))
        pc, _, r = self.pair()
        self.assertTrue(r["pending"], r)
        self.assertEqual(self.pending()["name"], "Chris's Mac")
        self.assertTrue(self.c.call("devmode_pair", accept=True)["ok"])
        self.assertTrue(pc.ask({"pair_wait": r["session"]})["added"])
        pc.close()
        self.c.call("setup", done=True)
        time.sleep(0.2)
        self.assertEqual(self.announcer.updates[-1], (CONSOLE_ID, "dev"))

    def test_a_port_in_use(self):
        self.patch(devmode, "LISTEN_RETRY_S", (0.2, 0.4))
        taken = socket.create_server(("127.0.0.1", 0))
        self.start()
        self.svc.devmode.pairer.want_port = taken.getsockname()[1]
        self.c.call("devmode", on=True)
        d = self.dev(lambda d: d["on"] and not d["busy"] and d["pair"]["error"])
        self.assertEqual((d["pair"]["listening"], d["pair"]["error"]), (False, "port_busy"))
        self.assertEqual(self.announcer.updates[-1], (CONSOLE_ID, "off"), "not dev without a listener")
        taken.close()
        d = self.dev(lambda d: d["pair"]["listening"], timeout=3)
        self.assertIsNone(d["pair"]["error"])
        self.assertTrue(self.eventually(lambda: self.announcer.updates[-1] == (CONSOLE_ID, "dev")))


class ParentAuthorization(DevBase):
    def test_authorize_the_actual_pending_key_even_if_controls_changed(self):
        c = self.start()
        self.turn_on()
        pc, _, request = self.pair()
        self.addCleanup(pc.close)
        fp = self.pending()["fingerprint"]
        self.sup.authorize = lambda m: (m["action"], m["target"], m["token"]) == ("devmode_pair", fp, "grant")
        denied = c.call("devmode_pair", accept=True, allowed=True, parent=True)
        self.assertEqual(denied["error"], "parent_required")
        self.assertFalse(os.path.exists(self.keys))
        self.assertEqual(c.call("devmode_pair", accept=True, fingerprint="stale", token="grant")["error"],
                         "not_pending")
        self.assertTrue(c.call("devmode_pair", accept=True, fingerprint=fp, token="grant")["ok"])
        self.assertTrue(pc.ask({"pair_wait": request["session"]})["added"])
        self.assertEqual(c.call("devmode", on=False, token="grant")["error"], "parent_required")
        self.assertEqual(c.call("devmode_keys", token="grant")["error"], "parent_required")
        self.assertEqual(self.units, ["couchmix-devmode@on.service"])
        self.assertNotIn('"grant"', self.logged_text())

    def test_expired_prompt_cannot_be_authorized(self):
        c = self.start()
        self.turn_on()
        pc, _, request = self.pair()
        self.addCleanup(pc.close)
        fp = self.pending()["fingerprint"]
        def delayed(msg):
            self.svc.devmode.pairer.pending["until"] = time.monotonic() - 1
            return True
        self.sup.authorize = delayed
        self.assertEqual(c.call("devmode_pair", accept=True, fingerprint=fp)["error"], "expired")
        self.assertEqual(pc.ask({"pair_wait": request["session"]})["error"], "expired")
        self.assertFalse(os.path.exists(self.keys))

    def test_review_card_and_interactive_keys_and_revoke_only_one(self):
        c = self.start()
        self.turn_on()
        # Prepared-card keys are in authorized_keys before their first pairing.
        card = devhelper.parse_key(RSA.replace("me@mac", "on-card"))
        devhelper.add_key(self.keys, card)
        pc, _, _ = self.pair()
        self.addCleanup(pc.close)
        fp = self.pending()["fingerprint"]
        self.assertTrue(c.call("devmode_pair", accept=True, fingerprint=fp)["ok"])
        self.sup.authorize = lambda m: m["token"] == "manage" and m["action"] in ("devmode_keys", "devmode_revoke")
        review = c.call("devmode_keys", token="manage")
        self.assertEqual(review["keys"], [
            {"fingerprint": card.fingerprint(), "comment": "on-card", "name": ""},
            {"fingerprint": fp, "comment": "me@mac", "name": "Chris's Mac"}])
        self.assertEqual(c.call("devmode_revoke", fingerprint=fp)["error"], "parent_required")
        self.assertEqual(len(devhelper.installed_keys(self.keys)), 2)
        self.assertFalse(any(a[0] == "pkill" for _, a in self.ran))
        r = c.call("devmode_revoke", token="manage", fingerprint=fp)
        self.assertTrue(r["ok"])
        self.assertEqual(self.sup.authorizations[-1]["target"], fp)
        self.assertEqual(r["keys"], review["keys"][:1])
        self.assertGreater(r["keys_revision"], review["keys_revision"])
        self.assertEqual([a for _, a in self.ran if a[0] == "pkill"],
                         [["pkill", "-KILL", "-u", str(os.getuid()), "-x", "sshd|sshd-session"]])
        self.assertTrue(self.svc.devmode.listening)
        self.assertEqual(c.call("devmode_revoke", token="manage", fingerprint=fp)["error"], "key_not_found")
        self.stop()
        self.assertEqual(self.start().call("devmode_keys", token="manage")["keys"], review["keys"][:1])

    def test_revoke_reports_failure_to_disconnect_and_cancels_pending_duplicate(self):
        c = self.start()
        self.turn_on()
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        pc, _, request = self.pair()
        self.addCleanup(pc.close)
        self.replies["pkill"] = (2, "", "failed")
        r = c.call("devmode_revoke", fingerprint=self.pending()["fingerprint"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "session_close_failed")
        self.assertEqual(r["keys"], [])
        self.assertEqual(pc.ask({"pair_wait": request["session"]})["error"], "declined")
        self.assertEqual(c.call("devmode_pair", accept=True)["error"], "not_pending")

    def test_review_detects_external_replacement_at_the_same_count(self):
        self.patch(devmode, "STATE_CHECK_S", 0.1)
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        c = self.start()
        rev = c.call("devmode_keys")["keys_revision"]
        with open(self.keys, "w") as f:
            f.write(RSA + "\n")
        self.dev(lambda d: d["keys"] == 1 and d["keys_revision"] > rev)
        self.assertEqual(c.call("devmode_keys")["keys"][0]["fingerprint"], devhelper.parse_key(RSA).fingerprint())


class Development(DevBase):
    def request(self, key=ED):
        pc, hello, pending = self.pair(key, access="development", name="Jo’s laptop")
        self.addCleanup(pc.close)
        self.assertEqual(hello["access"], "development")
        self.assertEqual(pending["access"], "development")
        p = self.pending()
        self.assertEqual(p["access"], "development")
        self.assertEqual(p["fingerprint"], devhelper.parse_key(key).fingerprint())
        self.assertEqual(p["name"], "Jo’s laptop")
        self.assertIs(type(p["n"]), int)
        self.assertNotEqual(p["code"], their_code(key, HOST_KEY, CONSOLE_ID, NC, NS))
        return {k: p[k] for k in ("access", "fingerprint", "n")}, lambda: pc.ask({"pair_wait": pending["session"]})

    def test_only_approve_the_authorized_request(self):
        c = self.start()
        self.turn_on()
        request, wait = self.request()
        target = f'development:{request["fingerprint"]}:{request["n"]}'
        self.sup.authorize = lambda m: (m["action"], m["target"], m["token"]) == ("devmode_pair", target, "allow")
        self.assertEqual(c.call("devmode_pair", accept=True, **request)["error"], "parent_required")
        self.assertEqual(self.sup.authorizations[-1]["target"], target)
        for wrong in ({}, {"n": False}, {"n": request["n"] - 1}, {"access": "full"},
                      {"fingerprint": "another"}, {"target": request["fingerprint"]}):
            reply = c.call("devmode_pair", accept=True, token="allow", **({**request, **wrong} if wrong else {}))
            self.assertEqual(reply["error"], "not_pending", wrong)
        self.assertFalse(os.path.exists(self.keys))
        self.assertTrue(c.call("devmode_pair", accept=True, token="allow", **request)["ok"])
        outcome = wait()
        self.assertTrue(outcome["ok"] and outcome["added"])
        self.assertEqual(outcome["access"], "development")
        state = c.call("devmode")["devmode"]
        self.assertEqual((state["keys"], state["development_keys"]), (0, 1))
        self.assertEqual(state["pair"]["last"]["access"], "development")
        credential = self.credential()
        self.assertTrue(authorized(self.home, credential))
        self.assertNotIn(credential, self.logged_text() + json.dumps(c.msgs) + json.dumps(outcome))

    def credential(self):
        record = Path(self.keys).read_text().splitlines()[0]
        self.assertRegex(record, r'^restrict,command="/usr/bin/env -i /usr/bin/python3 -I '
                                 r'couchmix-console/supervisor/dev_agent\.py [0-9a-f]{64}" ssh-ed25519 ')
        return record.split('"')[1].split()[-1]

    def test_decline_replay_and_expiration(self):
        c = self.start()
        self.turn_on()
        old, wait = self.request()
        self.sup.authorize = lambda m: False
        self.assertTrue(c.call("devmode_pair", accept=False, **old)["ok"])
        self.assertEqual(wait()["error"], "declined")
        self.gap()
        new, wait = self.request()
        self.assertNotEqual(old["n"], new["n"])
        self.assertEqual(c.call("devmode_pair", accept=True, **old)["error"], "not_pending")
        self.assertEqual(c.call("devmode_pair", accept=False, **old)["error"], "not_pending")

        def delayed(msg):
            self.svc.devmode.pairer.pending["until"] = time.monotonic() - 1
            return True

        self.sup.authorize = delayed
        self.assertEqual(c.call("devmode_pair", accept=True, **new)["error"], "expired")
        self.assertEqual(wait()["error"], "expired")
        self.assertFalse(os.path.exists(self.keys))

    def test_roles_must_use_separate_credentials(self):
        c = self.start()
        self.turn_on()
        for key, access in ((ED, None), (ED, "unknown"), (ED, {}), (RSA, "development")):
            pc, hello = self.hello(key, access=access)
            pc.close()
            self.assertEqual(hello["error"], "bad_key" if key == RSA else "bad_request")
            self.gap()
        for development in (False, True):
            devhelper.add_key(self.keys, devhelper.parse_key(ED), development=development)
            before = Path(self.keys).read_bytes()
            if development:
                pc, _, r = self.pair()
                self.addCleanup(pc.close)
                self.assertEqual(c.call("devmode_pair", accept=True)["error"], "key_in_use")
                outcome = pc.ask({"pair_wait": r["session"]})
            else:
                request, wait = self.request()
                self.assertEqual(c.call("devmode_pair", accept=True, **request)["error"], "key_in_use")
                outcome = wait()
            self.assertEqual(outcome["error"], "key_in_use")
            self.assertEqual(Path(self.keys).read_bytes(), before)
            os.remove(self.keys)
            self.gap()

    def test_separate_reviews_revoke_while_pending_and_reapprove(self):
        devhelper.add_key(self.keys, devhelper.parse_key(ED), development=True, name="Jo’s laptop")
        devhelper.add_key(self.keys, devhelper.parse_key(HOST_KEY), development=True, name="Sam’s laptop")
        devhelper.add_key(self.keys, devhelper.parse_key(RSA))
        credential = self.credential()
        c = self.start()
        self.turn_on()
        request, wait = self.request()
        fp = request["fingerprint"]
        full = c.call("devmode_keys")["keys"]
        self.assertEqual([key["fingerprint"] for key in full], [devhelper.parse_key(RSA).fingerprint()])
        self.assertEqual(c.call("devmode_revoke", fingerprint=fp)["error"], "key_not_found")
        self.sup.authorize = lambda m: m["token"] == "review" and m["action"] in ("development_keys", "development_revoke")
        self.assertEqual(c.call("development_keys")["error"], "parent_required")
        self.assertEqual(c.call("development_revoke", fingerprint=fp)["error"], "parent_required")
        review = c.call("development_keys", token="review")
        self.assertEqual(review["keys"][0], {"fingerprint": fp, "comment": "me@mac", "name": "Jo’s laptop"})
        self.assertEqual(review["keys"][1]["name"], "Sam’s laptop")
        self.assertTrue(authorized(Path(self.home), credential))
        revoked = c.call("development_revoke", fingerprint=fp, token="review")
        self.assertEqual(self.sup.authorizations[-1]["target"], fp)
        self.assertTrue(revoked["ok"])
        self.assertEqual(revoked["keys"], review["keys"][1:])
        self.assertGreater(revoked["keys_revision"], review["keys_revision"])
        self.assertEqual(wait()["error"], "declined")
        self.assertTrue(self.eventually(lambda: "development_revoked" in self.sup.cmds))
        self.assertFalse(any(a[0] == "pkill" for _, a in self.ran))
        self.assertFalse(authorized(self.home, credential))
        self.stop()
        self.sup.authorize = lambda m: True
        self.sup.cmds.clear()
        c = self.start()
        self.assertEqual(c.call("devmode_keys")["keys"], full)
        self.assertEqual(c.call("development_keys")["keys"], revoked["keys"])
        request, wait = self.request()
        self.assertTrue(c.call("devmode_pair", accept=True, **request)["ok"])
        self.assertTrue(wait()["added"])
        self.assertFalse(authorized(self.home, credential))
        self.assertTrue(self.eventually(lambda: "development_revoked" in self.sup.cmds))
        self.sup.cmds.clear()
        self.assertTrue(c.call("devmode", on=False)["ok"])
        self.dev(lambda d: not d["busy"] and not d["on"] and not d["development_keys"])
        self.assertTrue(self.eventually(lambda: "development_revoked" in self.sup.cmds))
        self.assertFalse(os.path.exists(self.keys))

    def test_credential_must_still_be_an_actual_forced_key(self):
        key = devhelper.parse_key(ED)
        devhelper.add_key(self.keys, key, development=True)
        self.assertFalse(devhelper.add_key(self.keys, key, development=True))
        credential = self.credential()
        record = Path(self.keys).read_bytes()
        for other in ("", "x"*64, credential.upper(), credential + '"', [], None):
            self.assertFalse(authorized(self.home, other))
        for changed in (b"# " + record, RSA.encode() + b" " + record, record.replace(b"restrict,", b""),
                        record.replace(b"dev_agent", b"other"), record.replace(ED.encode(), b"ssh-ed25519 bogus")):
            Path(self.keys).write_bytes(changed)
            self.assertFalse(authorized(self.home, credential))
        Path(self.keys).rename(self.keys + ".old")
        os.symlink(self.keys + ".old", self.keys)
        self.assertFalse(authorized(self.home, credential))
        os.unlink(self.keys)
        os.mkfifo(self.keys)
        self.assertFalse(authorized(self.home, credential))


class Pairing(DevBase):
    def test_the_whole_exchange(self):
        """couchmix-dev pair, message by message, the code worked out on
        both ends from the spec's nonces, then Allow on the TV."""
        self.start()
        self.turn_on()
        pc, hello = self.hello(ECDSA)
        self.assertEqual(hello, {"ok": True, "id": CONSOLE_ID, "host_key": HOST_KEY.rsplit(" ", 1)[0],
                                 "nonce": NS.hex(), "user": self.svc.devmode.user})
        r = pc.ask({"reveal": NC.hex()})
        session = r.pop("session")
        self.assertRegex(session, r"^[0-9a-f]{32}$")
        self.assertEqual(r, {"ok": True, "pending": True, "for_s": 300})
        code = their_code(ECDSA, hello["host_key"], hello["id"], NC, bytes.fromhex(hello["nonce"]))
        p = self.pending()
        fp = devhelper.parse_key(ECDSA).fingerprint()
        self.assertEqual({k: v for k, v in p.items() if k != "for_s"},
                         {"code": code, "fingerprint": fp, "comment": "me@mac", "name": "Chris's Mac",
                          "peer": "127.0.0.1", "access": "full", "n": p["n"]})
        self.assertTrue(295 <= p["for_s"] <= 300, p)
        self.assertEqual(self.c.call("devmode")["devmode"]["keys"], 0, "not added before Allow")
        # pair_wait on the same connection, held until the TV answers.
        pc.s.sendall((json.dumps({"pair_wait": session}) + "\n").encode())
        time.sleep(0.2)
        self.assertTrue(self.c.call("devmode_pair", accept=True)["ok"])
        done = {"ok": True, "added": True, "user": self.svc.devmode.user, "host": self.svc.devmode.host,
                "id": CONSOLE_ID, "fingerprint": fp}
        self.assertEqual(pc.reply(), done)
        pc.close()
        with open(self.keys) as f:
            self.assertEqual(f.read(), ECDSA + "\n")
        d = self.dev(lambda d: d["pair"]["last"])
        self.assertEqual(d["pair"]["last"], {"result": "added", "fingerprint": fp, "comment": "me@mac",
                                             "name": "Chris's Mac", "added": True, "n": 1})
        self.assertIsNone(d["pair"]["pending"])
        self.assertEqual(d["keys"], 1)
        # Asked again after: the outcome's kept.
        again = self.wait_on(session)
        self.assertEqual(again.reply(), done)
        again.close()
        self.assertEqual(self.c.call("devmode_pair", accept=True)["error"], "not_pending")
        text = self.logged_text()
        self.assertNotIn(code, text, "the code is never logged")
        self.assertNotIn(NC.hex(), text)

    def test_pair_wait_before_and_after_the_answer(self):
        """The connection that paired can go; another waits, and one after
        the answer gets it at once."""
        self.start()
        self.turn_on()
        pc, _, r = self.pair(RSA)
        pc.close()
        self.pending()
        waiter = self.wait_on(r["session"])
        time.sleep(0.2)
        self.assertIsNotNone(self.svc.devmode.pairer.pending, "still on the TV, the computer gone")
        self.assertTrue(self.c.call("devmode_pair", accept=True)["ok"])
        first = waiter.reply()
        self.assertTrue(first["added"], first)
        waiter.close()
        late = self.wait_on(r["session"])
        self.assertEqual(late.reply(), first)
        late.close()

    def test_a_key_already_there(self):
        devhelper.add_key(self.keys, devhelper.parse_key(ED))
        self.start()
        self.turn_on()
        pc, _, r = self.pair(ED)
        self.c.call("devmode_pair", accept=True)
        self.assertEqual(pc.ask({"pair_wait": r["session"]})["added"], False)
        pc.close()
        self.assertEqual(devhelper.count_keys(self.keys), 1)

    def test_a_computer_the_tv_doesnt_allow(self):
        self.start()
        self.turn_on()
        pc, _, r = self.pair(RSA)
        waiter = self.wait_on(r["session"])
        self.assertEqual(self.pending()["fingerprint"], devhelper.parse_key(RSA).fingerprint())
        self.assertTrue(self.c.call("devmode_pair", accept=False)["ok"])
        self.assertEqual(waiter.reply(), {"ok": False, "error": "declined"})
        self.assertEqual(pc.ask({"pair_wait": r["session"]}), {"ok": False, "error": "declined"})
        self.assertFalse(os.path.exists(self.keys))
        d = self.dev(lambda d: d["pair"]["last"])
        self.assertEqual(d["pair"]["last"]["result"], "declined")
        self.assertTrue(d["pair"]["listening"], "still listening for the next")
        pc.close()
        waiter.close()

    def test_the_prompt_runs_out(self):
        self.patch(devmode, "PROMPT_S", 0.4)
        self.start()
        self.turn_on()
        pc, _, r = self.pair()
        self.assertEqual(r["for_s"], 0)  # int(0.4)
        self.assertEqual(pc.ask({"pair_wait": r["session"]}), {"ok": False, "error": "expired"})
        d = self.dev(lambda d: d["pair"]["last"])
        self.assertEqual((d["pair"]["last"]["result"], d["pair"]["pending"]), ("expired", None))
        self.assertEqual(self.c.call("devmode_pair", accept=True)["error"], "not_pending")
        self.assertFalse(os.path.exists(self.keys))
        pc.close()

    def test_an_outcome_is_kept_only_so_long(self):
        self.patch(devmode, "KEPT_S", 0.3)
        self.start()
        self.turn_on()
        pc, _, r = self.pair()
        self.c.call("devmode_pair", accept=False)
        self.assertEqual(pc.ask({"pair_wait": r["session"]})["error"], "declined")
        pc.close()
        time.sleep(0.5)
        w = self.wait_on(r["session"])
        self.assertEqual(w.reply(), {"ok": False, "error": "unknown_session"})
        w.close()

    def test_a_reveal_that_isnt_what_was_committed(self):
        """What a relay would have to do to steer the code: it can't."""
        self.start()
        self.turn_on()
        pc, hello = self.hello(nc=NC)
        self.assertTrue(hello["ok"])
        self.assertEqual(pc.ask({"reveal": (b"\x03" * 32).hex()}), {"ok": False, "error": "bad_reveal"})
        self.assertIsNone(pc.reply(), "closed")
        pc.close()
        self.assertIsNone(self.c.call("devmode")["devmode"]["pair"]["pending"])

    def test_one_prompt_at_a_time(self):
        self.start()
        self.turn_on()
        # Two computers past the hello; the first to reveal gets the TV.
        a, ha = self.hello(ED)
        self.gap()
        b, hb = self.hello(RSA, nc=b"\x05" * 32)
        self.assertTrue(ha["ok"] and hb["ok"])
        ra = a.ask({"reveal": NC.hex()})
        self.assertTrue(ra["pending"])
        self.assertEqual(b.ask({"reveal": (b"\x05" * 32).hex()}), {"ok": False, "error": "busy"})
        self.gap()
        c, hc = self.hello(ECDSA)
        self.assertEqual(hc, {"ok": False, "error": "busy"})
        self.assertEqual(self.pending()["fingerprint"], devhelper.parse_key(ED).fingerprint())
        self.c.call("devmode_pair", accept=True)
        self.assertTrue(a.ask({"pair_wait": ra["session"]})["added"])
        for x in (a, b, c):
            x.close()
        with open(self.keys) as f:
            self.assertEqual(f.read(), ED + "\n")
        self.gap()
        pc, h = self.hello(RSA)
        self.assertTrue(h["ok"], "and the next one after it")
        pc.close()

    def test_one_new_request_a_moment_from_anyone(self):
        self.patch(devmode, "TRY_GAP_S", 0.5)
        self.start()
        self.turn_on()
        a, ha = self.hello()
        self.assertTrue(ha["ok"])
        b, hb = self.hello()
        self.assertEqual((hb["ok"], hb["error"]), (False, "slow_down"))
        self.assertEqual(hb["retry_s"], 1)
        r = self.svc.devmode.pairer.hello({"peer": "::1"}, {"pair": 1, "key": ED, "commit": their_commit(NC)})
        self.assertEqual(r["error"], "slow_down", "shared: more addresses don't buy more")
        # pair_wait isn't a new request: it's never held back.
        ra = a.ask({"reveal": NC.hex()})
        w = self.wait_on(ra["session"])
        self.c.call("devmode_pair", accept=False)
        self.assertEqual(w.reply()["error"], "declined")
        for x in (a, b, w):
            x.close()
        time.sleep(0.55)
        pc, h = self.hello()
        self.assertTrue(h["ok"])
        pc.close()

    def test_too_many_misses_and_the_tv_gets_a_rest(self):
        self.patch(devmode, "COOLDOWN_S", 1.0)
        self.start()
        self.turn_on()
        for n in range(devmode.MISSES_MAX):
            self.gap()
            pc, _, r = self.pair(nc=bytes([n + 10]) * 32)
            self.assertTrue(r["pending"], r)
            self.assertTrue(self.c.call("devmode_pair", accept=False)["ok"])
            self.assertEqual(pc.ask({"pair_wait": r["session"]})["error"], "declined")
            pc.close()
        self.gap()
        pc, r = self.hello()
        self.assertEqual((r["error"], r["retry_s"]), ("slow_down", 1))
        pc.close()
        self.assertEqual(len(self.logged("devmode_pair_cooldown")), 1)
        time.sleep(1.05)
        pc, r = self.hello()
        self.assertTrue(r["ok"], r)
        pc.close()

    def test_misses_spread_out_dont_add_up(self):
        self.patch(devmode, "MISSES_S", 0.5)
        self.patch(devmode, "PROMPT_S", 0.1)
        self.start()
        self.turn_on()
        for n in range(devmode.MISSES_MAX + 1):
            if n == devmode.MISSES_MAX - 1:
                time.sleep(0.5)  # the first ones are past MISSES_S
            self.gap()
            pc, _, r = self.pair(nc=bytes([n + 10]) * 32)
            self.assertTrue(r.get("pending"), (n, r))
            self.assertEqual(pc.ask({"pair_wait": r["session"]})["error"], "expired")
            pc.close()
        self.assertEqual(self.logged("devmode_pair_cooldown"), [])

    def test_bad_requests(self):
        self.start()
        self.turn_on()
        good = {"pair": 1, "key": ED, "commit": their_commit(NC)}
        for bad in ({**good, "pair": 2}, {**good, "pair": True}, {**good, "key": 5},
                    {k: good[k] for k in ("pair", "key")}, {**good, "commit": their_commit(NC).upper()},
                    {**good, "commit": "ab" * 31},
                    {**good, "name": 7}, {"hello": 1}, [1, 2], {"reveal": NC.hex()}):
            self.gap()
            pc = Computer(self.port())
            self.assertEqual(pc.ask(bad), {"ok": False, "error": "bad_request"}, bad)
            pc.close()
        for raw in (b"\x00\xff garbage\n", b"not json\n", b"[\n"):
            pc = Computer(self.port())
            self.assertEqual(pc.ask(None, raw=raw)["error"], "bad_request", raw)
            pc.close()
        # A reveal that isn't 64 hex, and a second hello where the reveal goes.
        for bad in ({"reveal": "xyz"}, {"reveal": "AB" * 32}, {"reveal": 1}, good):
            self.gap()
            pc, h = self.hello()
            self.assertTrue(h["ok"])
            self.assertEqual(pc.ask(bad), {"ok": False, "error": "bad_request"}, bad)
            pc.close()
        # pair_wait wants a session.
        pc = Computer(self.port())
        self.assertEqual(pc.ask({"pair_wait": 5}), {"ok": False, "error": "bad_request"})
        pc.close()
        pc = Computer(self.port())
        self.assertEqual(pc.ask({"pair_wait": "0" * 32}), {"ok": False, "error": "unknown_session"})
        pc.close()
        self.assertIsNone(self.c.call("devmode")["devmode"]["pair"]["pending"])

    def test_bad_keys(self):
        self.start()
        self.turn_on()
        for bad in ('command="sh" ' + ED, "ssh-dss AAAAB3NzaC1kc3MAAACBAP", "hello", ED.replace("A", "!", 1), ""):
            self.gap()
            pc, r = self.hello(bad)
            self.assertEqual(r["error"], "bad_key", bad)
            self.assertTrue(r["detail"])
            pc.close()
        self.assertFalse(os.path.exists(self.keys))

    def test_a_name_made_printable(self):
        self.start()
        self.turn_on()
        pc, _, _ = self.pair(name="  my\x1b[2Jmac\n" + "x" * 80)
        self.assertEqual(self.pending()["name"], ("my[2Jmac" + "x" * 80)[:40])
        pc.close()
        self.c.call("devmode_pair", accept=False)
        self.gap()
        pc, _, _ = self.pair(nc=b"\x07" * 32, name=None)
        self.assertEqual(self.pending()["name"], "")
        pc.close()

    def test_no_host_key(self):
        self.start()
        self.turn_on()
        os.remove(self.host_key)
        pc, r = self.hello()
        self.assertEqual(r, {"ok": False, "error": "no_host_key"})
        pc.close()
        with open(self.host_key, "w") as f:
            f.write(RSA + "\n")  # not the ed25519 key the computer pins
        self.gap()
        pc, r = self.hello()
        self.assertEqual(r["error"], "no_host_key")
        pc.close()

    def test_no_machine_id(self):
        os.remove(os.path.join(self.tmp, "machine-id"))
        self.start()
        self.turn_on()
        pc, r = self.hello()
        self.assertEqual(r, {"ok": False, "error": "no_id"})
        pc.close()

    def test_a_key_that_cant_be_written(self):
        self.start()
        self.turn_on()
        os.makedirs(self.keys)  # a directory where the file goes
        pc, _, r = self.pair()
        self.assertTrue(self.c.call("devmode_pair", accept=True)["ok"])
        got = pc.ask({"pair_wait": r["session"]})
        self.assertEqual((got["ok"], got["error"]), (False, "write_failed"))
        pc.close()
        self.assertEqual(self.dev(lambda d: d["pair"]["last"])["pair"]["last"]["result"], "write_failed")

    def test_not_from_elsewhere(self):
        self.start()
        self.turn_on()
        self.patch(devmode, "nearby", lambda addr, networks=(): False)
        pc = Computer(self.port())
        self.assertEqual(pc.reply(), {"ok": False, "error": "not_nearby"})
        pc.close()
        self.assertEqual(self.logged("devmode_pair_try")[-1]["result"], "not_nearby")

    def test_slow_long_and_crowding_clients(self):
        self.patch(devmode, "CONN_S", 0.3)
        self.start()
        self.turn_on()
        port = self.port()
        # Silent: dropped after CONN_S.
        s = socket.create_connection(("127.0.0.1", port))
        s.settimeout(2)
        self.assertEqual(s.recv(100), b"")
        s.close()
        # Silent after its hello: CONN_S for each line.
        pc, h = self.hello()
        self.assertTrue(h["ok"])
        pc.s.settimeout(2)
        self.assertEqual(pc.f.readline(), b"")
        pc.close()
        # Too long without a line.
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            try:
                s.sendall(b"x" * (devmode.LINE_MAX + 10))
            except OSError:
                pass
            got = s.makefile("rb").readline()
        self.assertEqual(json.loads(got)["error"], "bad_request")
        # Four at once, and a fifth is told it's busy.
        idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(devmode.CONNS_MAX)]
        time.sleep(0.05)
        pc = Computer(port)
        self.assertEqual(pc.reply(), {"ok": False, "error": "busy"})
        pc.close()
        for s in idle:
            s.close()

    def test_a_waiter_isnt_timed_out(self):
        """pair_wait is held as long as the prompt is up, not CONN_S."""
        self.patch(devmode, "CONN_S", 0.2)
        self.start()
        self.turn_on()
        pc, _, r = self.pair()
        pc.s.sendall((json.dumps({"pair_wait": r["session"]}) + "\n").encode())
        time.sleep(0.5)
        self.c.call("devmode_pair", accept=True)
        self.assertTrue(pc.reply()["added"])
        pc.close()

    def test_the_answer_command(self):
        self.start()
        self.assertEqual(self.c.call("devmode_pair", accept=True)["error"], "not_pending")
        self.assertEqual(self.c.call("devmode_pair")["error"], "accept is true or false")
        self.assertEqual(self.c.call("devmode_pair", accept=1)["error"], "accept is true or false")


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
        tmp = tempfile.mkdtemp(prefix="couchmix-net-")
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
