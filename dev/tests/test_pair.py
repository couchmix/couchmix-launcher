#!/usr/bin/env python3
"""couchmix-dev pair: this computer's key to a console in developer mode,
allowed with one press on its TV. Against a pretend console on 127.0.0.1
that speaks the pairing protocol's five messages over a real socket and
works the code out by its own copy of the spec's formula (checked against
the spec's test vector, as couchmix-dev's is): the right code, a code a
relay in the middle would make the TV show instead, Allow, Don't allow,
nobody answering, and what's written (consoles.json, the known_hosts pin,
pairing.json, which never holds the code).

  python3 -m unittest discover -s dev/tests -p test_pair.py -v
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import secrets
import shutil
import socket
import threading
import time
import unittest
from unittest import mock

from test_find import ID, HOST_KEY, Responder, State, cd, console, ed_key, silent

CLIENT_KEY = ed_key("this computer", "me@laptop")


def lp(b):
    return len(b).to_bytes(4, "big") + b


def blob(line):
    return base64.b64decode(line.split()[1])


def spec_commit(nc):
    return hashlib.sha256(b"couchmix-pair-commit\0" + nc).hexdigest()


def spec_code(client_blob, host_blob, cid, nc, ns, development=False):
    domain = b"couchmix-pair-development-v1\0" if development else b"couchmix-pair-v1\0"
    d = hashlib.sha256(domain + lp(client_blob) + lp(host_blob) + lp(cid.encode())
                       + lp(nc) + lp(ns)).digest()
    return "%06d" % (int.from_bytes(d[:8], "big") % 1_000_000)


def fingerprint(line):
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob(line)).digest()).decode().rstrip("=")


class FakeConsole:
    """The console's pairing listener, as the spec has it. answer is what
    the TV says once the prompt is up: "allow", "decline", "expire", or
    None (nobody, yet: decide() later). tv_key, when given, is the client
    key the TV's code is worked out with: what a relay that swapped in its
    own key would make it show. error answers message 1 with that error;
    reply2 overrides fields of message 2."""

    def __init__(self, cid=ID, answer="allow", user="couchmix", host_key=HOST_KEY, tv_key=None, error=None,
                 reply2=None, for_s=300):
        self.cid, self.answer, self.user, self.host_key = cid, answer, user, host_key
        self.tv_key, self.error, self.reply2, self.for_s = tv_key, error, reply2 or {}, for_s
        self.development = False  # by default an old console ignores "access"
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        self.shown = []        # the codes the TV showed
        self.added = []        # the keys it took
        self.received = []     # every message, in order
        self.sessions = {}     # session: (key, an Event, the outcome)
        self.cv = threading.Condition()
        threading.Thread(target=self.accept, daemon=True).start()

    @property
    def code(self):
        return self.shown[-1]

    def accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def send(self, c, msg):
        if self.development and msg.get("ok"):
            msg.setdefault("access", "development")
        c.sendall((json.dumps(msg) + "\n").encode())

    def serve(self, c):
        with c:
            f = c.makefile("rb")
            line = f.readline()
            if not line:
                return
            m = json.loads(line)
            self.received.append(m)
            if "pair_wait" in m:
                with self.cv:
                    s = self.sessions.get(m["pair_wait"])
                    if s is None:
                        return self.send(c, {"ok": False, "error": "unknown_session"})
                    self.cv.wait_for(lambda: s["outcome"] is not None, timeout=10)
                    return self.send(c, s["outcome"] or {"ok": False, "error": "expired"})
            if m.get("pair") != 1:
                return self.send(c, {"ok": False, "error": "bad_request"})
            if self.error:
                return self.send(c, {"ok": False, "error": self.error})
            key, commit = m["key"], m["commit"]
            ns = secrets.token_bytes(32)
            self.send(c, dict({"ok": True, "id": self.cid, "host_key": self.host_key, "nonce": ns.hex(),
                               "user": self.user}, **self.reply2))
            line = f.readline()
            if not line:
                return  # the computer went: what it got didn't add up
            m = json.loads(line)
            self.received.append(m)
            nc = bytes.fromhex(m["reveal"])
            if spec_commit(nc) != commit:
                return self.send(c, {"ok": False, "error": "bad_reveal"})
            self.shown.append(spec_code(blob(self.tv_key or key), blob(self.host_key), self.cid, nc, ns,
                                        self.development))
            session = secrets.token_hex(16)
            with self.cv:
                self.sessions[session] = {"key": self.tv_key or key, "outcome": None}
            self.send(c, {"ok": True, "pending": True, "session": session, "for_s": self.for_s})
        if self.answer:
            threading.Timer(0.05, self.decide, args=(self.answer,)).start()

    def decide(self, answer):
        with self.cv:
            for s in self.sessions.values():
                if s["outcome"] is not None:
                    continue
                if answer == "allow":
                    self.added.append(s["key"])
                    s["outcome"] = {"ok": True, "added": True, "user": self.user, "host": "couchmix",
                                    "id": self.cid, "fingerprint": fingerprint(s["key"])}
                else:
                    s["outcome"] = {"ok": False, "error": "declined" if answer == "decline" else "expired"}
            self.cv.notify_all()

    def close(self):
        self.srv.close()


class NotATty(io.StringIO):
    def isatty(self):
        return False


class Tty(io.StringIO):
    def isatty(self):
        return True


class Crypto(unittest.TestCase):
    def test_the_spec_vector(self):
        nc, ns = b"\x01" * 32, b"\x02" * 32
        self.assertEqual(cd.pair_commit(nc), "55c3d9def0d8dde53aea257848003c0a8cef73b18d27ec6c6c14106312e0b7a4")
        self.assertEqual(cd.pair_code(bytes(range(51)), bytes(range(100, 151)), "21a43c32dcb2", nc, ns), "410411")
        self.assertEqual(spec_code(bytes(range(51)), bytes(range(100, 151)), "21a43c32dcb2", nc, ns), "410411")
        self.assertEqual(cd.pair_code(bytes(range(51)), bytes(range(100, 151)), ID, nc, ns, "development"), "184940")

    def test_every_input_counts(self):
        a = (blob(CLIENT_KEY), blob(HOST_KEY), ID, b"\x01" * 32, b"\x02" * 32)
        base = cd.pair_code(*a)
        for i, other in enumerate((blob(HOST_KEY), blob(CLIENT_KEY), "21a43c32dcb3", b"\x03" * 32, b"\x04" * 32)):
            b = list(a)
            b[i] = other
            self.assertNotEqual(cd.pair_code(*b), base, i)
        self.assertRegex(base, r"^\d{6}$")

    def test_host_keys(self):
        self.assertEqual(cd.check_host_key(HOST_KEY), HOST_KEY.rsplit(" ", 1)[0], "the comment isn't kept")
        for bad in (None, "", "ssh-ed25519", "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQ==",
                    "ssh-ed25519 !!!!", "ssh-ed25519 " + base64.b64encode(lp(b"ssh-ed25518") + lp(bytes(32))).decode(),
                    "ssh-ed25519 " + base64.b64encode(lp(b"ssh-ed25519") + lp(bytes(31))).decode(),
                    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA=="):
            with self.subTest(bad=bad), self.assertRaises(cd.Fail):
                cd.check_host_key(bad)


class Pair(State):
    def setUp(self):
        super().setUp()
        self.con = FakeConsole()
        self.addCleanup(self.con.close)
        self.pub = os.path.join(self.tmp, "id_ed25519.pub")
        self.priv = os.path.join(self.tmp, "id_ed25519")
        with open(self.pub, "w") as f:
            f.write(CLIENT_KEY + "\n")
        with open(self.priv, "w") as f:
            f.write("-----BEGIN OPENSSH PRIVATE KEY-----\n-----END OPENSSH PRIVATE KEY-----\n")
        self.stdin = NotATty()

    def pair(self, *args, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(cd.sys, "stdin", stdin or self.stdin):
            try:
                rc = cd.main(["pair", *args])
            except SystemExit as e:
                rc = e.code
        return rc or 0, out.getvalue(), err.getvalue()

    def start(self, *args, stdin=None):
        return self.pair("--console", "127.0.0.1", "--port", str(self.con.port), "--key", self.pub, *args,
                         stdin=stdin)

    def development(self):
        return self.pair("--console", "127.0.0.1", "--port", str(self.con.port), "--development", "--json")

    def read(self, name):
        with open(os.path.join(self.state, name)) as f:
            return f.read()

    def there(self, name):
        return os.path.exists(os.path.join(self.state, name))

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_development_pair_uses_a_separate_managed_key_and_persists_across_steps(self):
        full, _, private = cd.pair_key(None)
        self.con.development = True
        rc, out, err = self.development()
        self.assertEqual(rc, 0, out + err)
        request = self.con.received[0]
        self.assertEqual(request["access"], "development")
        self.assertNotEqual(blob(request["key"]), blob(full))
        self.assertEqual(json.loads(out)["fingerprint"], fingerprint(request["key"]))
        self.assertEqual(cd.load_pairing()["access"], "development")
        rc, out, err = self.pair("--code", self.con.code, "--no-wait", "--json")
        self.assertEqual(rc, 0, out + err)
        self.assertIn("parent PIN", json.loads(out)["instruction"])
        self.assertFalse(cd.read_pins())
        rc, out, err = self.pair("--finish", "--json")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["access"], "development")
        target = cd.console_for(ID, cd.load_consoles())
        self.assertEqual(target.access, "development")
        self.assertNotEqual(target.key, private)
        self.assertEqual(cd.pair_key(None, "development")[2], target.key)
        self.assertEqual(cd.pair_key(None)[0], full)
        self.assertEqual(self.con.added, [request["key"]])

    def test_no_custom_key_or_switching_a_pending_full_request(self):
        rc, _, err = self.start("--development")
        self.assertEqual(rc, 1)
        self.assertIn("separate managed key", err)
        self.assertEqual(self.con.received, [])
        self.start()
        rc, _, err = self.pair("--development", "--code", self.con.code)
        self.assertEqual(rc, 1)
        self.assertIn("full console access", err)
        self.assertFalse(cd.read_pins())

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_development_does_not_reveal_to_an_old_server_or_accept_a_downgraded_prompt(self):
        rc, out, _ = self.development()
        self.assertEqual(rc, 1)
        self.assertIn("didn't confirm development", out)
        self.assertEqual(len(self.con.received), 1)
        self.assertEqual(self.con.shown, [])
        self.con.reply2 = {"access": "development"}  # pending reply still missing access
        self.assertEqual(self.development()[0], 1)
        self.assertEqual(len(self.con.received), 3)
        self.assertFalse(cd.load_pairing())
        self.assertFalse(cd.read_pins())

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_invalid_development_outcome_preserves_previous_pair_and_pin(self):
        self.remember()
        before = cd.load_consoles(), cd.read_pins()
        self.con.development = True
        self.con.host_key = ed_key("new console")
        self.con.answer = None
        for change in ({"access": "full"}, {"fingerprint": None}, {"user": "root"}, {"id": None},
                       {"ok": False, "error": "declined"}, {"ok": False, "error": "key_in_use"}):
            with self.subTest(change=change):
                self.assertEqual(self.development()[0], 0)
                self.con.decide("allow")
                session = cd.load_pairing()["session"]
                self.con.sessions[session]["outcome"].update(change)
                rc, _, _ = self.pair("--code", self.con.code)
                self.assertEqual(rc, 1)
                self.assertFalse(cd.load_pairing())
                self.assertEqual((cd.load_consoles(), cd.read_pins()), before)

    def test_pair_then_the_code(self):
        rc, out, err = self.start("--json", "--name", "laptop\x1b[31m")
        self.assertEqual(rc, 0, out + err)
        r = json.loads(out)
        self.assertEqual(r["status"], "waiting_for_code")
        self.assertEqual((r["id"], r["addr"], r["expires_in"]), (ID, "127.0.0.1", 300))
        self.assertIn("Ask the user for the 6-digit code on the TV, then run couchmix-dev pair --code <code>",
                      r["instruction"])
        m1 = self.con.received[0]
        self.assertEqual((m1["pair"], m1["key"], m1["name"]), (1, CLIENT_KEY, "laptop[31m"))
        self.assertEqual(m1["commit"], spec_commit(bytes.fromhex(self.con.received[1]["reveal"])))
        # pairing.json: the hash of the code with a salt, never the code.
        p = json.loads(self.read("pairing.json"))
        code = self.con.code
        self.assertEqual(p["code_sha256"], hashlib.sha256(bytes.fromhex(p["salt"]) + code.encode()).hexdigest())
        self.assertNotIn(code, [str(v) for v in p.values()])
        self.assertFalse(any("code" == k for k in p))
        self.assertEqual((p["id"], p["addr"], p["port"], p["host_key"], p["key"]),
                         (ID, "127.0.0.1", self.con.port, HOST_KEY.rsplit(" ", 1)[0], self.priv))
        self.assertEqual(len(p["session"]), 32)
        self.assertAlmostEqual(p["expires"], time.time() + 300, delta=5)
        self.assertEqual(os.stat(os.path.join(self.state, "pairing.json")).st_mode & 0o777, 0o600)
        self.assertFalse(self.there("known_hosts"), "nothing pinned before the code")
        self.assertFalse(self.there("consoles.json"))

        rc, out, err = self.pair("--code", code[:3] + " " + code[3:], "--json")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out), {"status": "paired", "id": ID, "name": f"Couchmix {ID[:4]}",
                                           "user": "couchmix", "addr": "127.0.0.1", "added": True,
                                           "default": True})
        self.assertIn("Codes match. Choose Allow on the TV.", err)
        self.assertEqual(self.con.added, [CLIENT_KEY])
        self.assertEqual(self.read("known_hosts"), f"couchmix-{ID} {HOST_KEY.rsplit(' ', 1)[0]}\n")
        store = json.loads(self.read("consoles.json"))
        self.assertEqual(store["default"], ID)
        c = store["consoles"][ID]
        self.assertEqual({k: c[k] for k in ("name", "user", "addrs", "port", "key")},
                         {"name": f"Couchmix {ID[:4]}", "user": "couchmix", "addrs": ["127.0.0.1"],
                          "port": self.con.port, "key": self.priv})
        self.assertIsInstance(c["paired_at"], int)
        self.assertFalse(self.there("pairing.json"))
        for name in ("consoles.json", "known_hosts"):
            self.assertEqual(os.stat(os.path.join(self.state, name)).st_mode & 0o777, 0o600)

    def test_invalid_pairing_ports_fail_before_key_creation_or_network_io(self):
        with mock.patch.object(cd, "pair_key", side_effect=AssertionError("prepared a key")):
            for port in ("0", "-1", "65536", "70000"):
                with self.subTest(port=port):
                    rc, out, _ = self.pair("--console", "127.0.0.1", "--port", port, "--json")
                    self.assertEqual(rc, 1)
                    self.assertIn("--port must be a port between 1 and 65535", json.loads(out)["error"])

    def test_the_code_is_never_printed(self):
        rc, out, err = self.start()
        self.assertEqual(rc, 0, err)
        self.assertNotIn(self.con.code, out + err)
        self.assertIn("The TV is asking whether to allow this computer.", out)

    def test_interactive(self):
        """At a terminal, pair asks for the code and goes on."""
        typed = []
        with mock.patch("builtins.input", lambda prompt: typed.append(prompt) or self.con.code):
            rc, out, err = self.start(stdin=Tty())
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(typed, ["Code on the TV: "])
        self.assertIn("Codes match. Choose Allow on the TV.", out)
        self.assertIn(f"Paired with Couchmix {ID[:4]} ({ID})", out)
        self.assertEqual(self.con.added, [CLIENT_KEY])

    def test_the_wrong_code(self):
        """The TV shows a code worked out with another key (a relay's): the
        code the user reads doesn't match, nothing is pinned, and the user
        is told to say no on the TV."""
        self.con.tv_key = ed_key("a relay", "evil")
        self.con.answer = None
        self.start("--json")
        rc, out, _ = self.pair("--code", self.con.code, "--json")
        self.assertEqual(rc, 1)
        r = json.loads(out)
        self.assertEqual(r["status"], "code_mismatch")
        self.assertIn("Choose Don't allow on the TV", r["error"])
        self.assertFalse(self.there("pairing.json"))
        self.assertFalse(self.there("known_hosts"))
        self.assertFalse(self.there("consoles.json"))
        self.assertEqual(len([m for m in self.con.received if "pair_wait" in m]), 0, "nothing waited for")

    def test_a_code_typed_wrong(self):
        self.con.answer = None
        self.start()
        wrong = "%06d" % ((int(self.con.code) + 1) % 1_000_000)
        rc, _, err = self.pair("--code", wrong)
        self.assertEqual(rc, 1)
        self.assertIn("Don't allow", err)
        rc, _, err = self.pair("--code", self.con.code)
        self.assertEqual(rc, 1, "the pairing is gone: start again")
        self.assertIn("couchmix-dev pair first", err)
        rc, _, err = self.pair("--code", "12345")
        self.assertIn("6 digits", err)

    def test_declined_on_the_tv(self):
        self.con.answer = "decline"
        self.start()
        rc, out, err = self.pair("--code", self.con.code)
        self.assertEqual(rc, 1)
        self.assertIn("Codes match. Choose Allow on the TV.", out)
        self.assertIn("Don't allow was chosen", err)
        self.assertEqual(self.read("known_hosts"), "", "the pin is taken away again")
        self.assertFalse(self.there("consoles.json"))
        self.assertFalse(self.there("pairing.json"))

    def test_nobody_answered_on_the_tv(self):
        self.con.answer = "expire"
        self.start()
        rc, out, _ = self.pair("--code", self.con.code, "--json")
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out.splitlines()[-1])["status"], "expired")
        self.assertEqual(self.read("known_hosts"), "")

    def test_the_prompt_ran_out_here(self):
        self.con.answer = None
        self.start()
        p = json.loads(self.read("pairing.json"))
        p["expires"] = time.time() - 1
        cd.write_private(os.path.join(self.state, "pairing.json"), json.dumps(p))
        rc, out, _ = self.pair("--code", self.con.code, "--json")
        self.assertEqual(json.loads(out)["status"], "expired")
        self.assertFalse(self.there("pairing.json"))

    def test_no_wait_then_finish(self):
        """For a coding agent: stop once the codes match, so it can tell
        the user to choose Allow, then wait for it."""
        self.con.answer = None
        self.start("--json")
        rc, out, _ = self.pair("--code", self.con.code, "--no-wait", "--json")
        self.assertEqual(rc, 0)
        r = json.loads(out)
        self.assertEqual(r["status"], "codes_match")
        self.assertIn("choose Allow on the TV", r["instruction"])
        self.assertTrue(self.read("known_hosts").startswith(f"couchmix-{ID} ssh-ed25519 "))
        self.assertFalse(self.there("consoles.json"))
        threading.Timer(0.2, self.con.decide, args=("allow",)).start()
        rc, out, _ = self.pair("--finish", "--json")
        self.assertEqual(rc, 0, out)
        self.assertEqual(json.loads(out)["status"], "paired")
        self.assertIn(ID, json.loads(self.read("consoles.json"))["consoles"])

    def test_finish_before_the_code(self):
        self.con.answer = None
        self.start()
        rc, _, err = self.pair("--finish")
        self.assertEqual(rc, 1)
        self.assertIn("--code", err)

    def test_the_console_says_no(self):
        for error, said in (("busy", "already asking about another computer"),
                            ("slow_down", "wait a moment"), ("not_on", "Developer mode is off"),
                            ("no_host_key", "no SSH host key"), ("bad_key", "didn't take that key"),
                            ("\x1b[2Jodd", "the console said '[2Jodd'")):
            with self.subTest(error=error):
                self.con.error = error
                rc, _, err = self.start()
                self.assertEqual(rc, 1)
                self.assertIn(said, err)
                self.assertFalse(self.there("pairing.json"))

    def test_odd_answers_go_no_further(self):
        for reply2, said in (({"id": "21A43C32DCB2"}, "without a console id"),
                             ({"host_key": "ssh-rsa AAAAB3NzaC1yc2E="}, "host key"),
                             ({"user": "root; id"}, "a user that can't be one"),
                             ({"nonce": "00" * 16}, "without a nonce")):
            with self.subTest(reply2=reply2):
                self.con.reply2 = reply2
                rc, _, err = self.start()
                self.assertEqual(rc, 1)
                self.assertIn(said, err)
                self.assertEqual(len(self.con.received), 1, "no reveal sent")
                self.con.received.clear()
        self.assertFalse(self.there("pairing.json"))

    def test_nothing_listening(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        rc, _, err = self.pair("--console", "127.0.0.1", "--port", str(port), "--key", self.pub)
        self.assertEqual(rc, 1)
        self.assertIn("couldn't reach", err)

    def test_keys(self):
        rc, _, err = self.pair("--console", "127.0.0.1", "--key", self.priv)
        self.assertIn("private key", err)
        rc, _, err = self.pair("--console", "127.0.0.1", "--key", os.path.join(self.tmp, "none.pub"))
        self.assertIn("can't read", err)
        rc, out, err = self.pair("--console", "127.0.0.1", "--port", str(self.con.port), "--key", self.pub)
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(self.read("pairing.json"))["key"], self.priv)
        os.unlink(self.priv)  # the private half in an agent only: ssh -i takes the .pub
        self.con.answer = None
        self.start()
        self.assertEqual(json.loads(self.read("pairing.json"))["key"], self.pub)

    def found(self, *consoles):
        r = Responder(list(consoles))
        self.addCleanup(r.close)
        self.net(r.addr, sweep=[])
        return r

    def test_the_one_console_waiting_to_pair(self):
        self.found(console(addr="127.0.0.1", port=self.con.port),
                   console("bbbbbbbbbbbb", "off", host="b.local", addr="127.0.0.1"))
        rc, out, err = self.pair("--key", self.pub, "--json")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["id"], ID)
        rc, out, err = self.pair("--code", self.con.code)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(self.read("consoles.json"))["consoles"][ID]["name"], "Couchmix 21a4")

    def test_by_id(self):
        self.found(console(addr="127.0.0.1", port=self.con.port),
                   console("bbbbbbbbbbbb", host="b.local", addr="127.0.0.1", port=1))
        rc, out, err = self.pair("--console", ID, "--key", self.pub, "--json")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(json.loads(out)["id"], ID)

    def test_an_address_that_answers_as_another_console(self):
        self.found(console("bbbbbbbbbbbb", addr="127.0.0.1", port=self.con.port))
        rc, _, err = self.pair("--key", self.pub)
        self.assertEqual(rc, 1)
        self.assertIn("answered as console 21a43c32dcb2, not bbbbbbbbbbbb", err)

    def test_more_than_one_waiting(self):
        self.found(console("aaaaaaaaaaaa", host="a.local", addr="127.0.0.1"),
                   console("bbbbbbbbbbbb", host="b.local", addr="127.0.0.1"))
        rc, _, err = self.pair("--key", self.pub)
        self.assertEqual(rc, 1)
        self.assertIn("more than one console is waiting to pair: say which with --console ID", err)
        self.assertIn("aaaaaaaaaaaa", err)
        self.assertEqual(self.con.received, [])

    def test_none_waiting(self):
        self.found(console(state="off", addr="127.0.0.1"))
        rc, _, err = self.pair("--key", self.pub)
        self.assertEqual(rc, 1)
        self.assertIn("no console here is waiting to pair", err)
        self.assertIn("Settings > About > Developer mode > Turn on", err)

    def test_a_conflict_isnt_paired_with(self):
        self.found(console(addr="127.0.0.1", port=self.con.port),
                   console(name="Couchmix fake", host="evil.local", addr="127.0.0.1", port=self.con.port))
        rc, _, err = self.pair("--key", self.pub)
        self.assertEqual(rc, 1)
        rc, _, err = self.pair("--console", ID, "--key", self.pub)
        self.assertEqual(rc, 1)
        self.assertIn("more than one machine answered", err)
        self.assertEqual(self.con.received, [], "nothing sent to either")

    def test_nobody_on_the_network(self):
        self.net(silent(self), sweep=[])
        rc, out, _ = self.pair("--key", self.pub, "--json")
        self.assertEqual(rc, 1)
        self.assertIn("Nobody answered", json.loads(out)["error"])

    def test_paired_again_keeps_the_default(self):
        self.remember("eeeeeeeeeeee", addrs=["127.0.0.21"])
        self.start()
        rc, out, err = self.pair("--code", self.con.code)
        self.assertEqual(rc, 0, out + err)
        store = json.loads(self.read("consoles.json"))
        self.assertEqual(store["default"], "eeeeeeeeeeee")
        self.assertIn(f"couchmix-dev use {ID}", out)
        self.assertEqual(sorted(cd.read_pins()), sorted(["eeeeeeeeeeee", ID]))


if __name__ == "__main__":
    unittest.main()
