#!/usr/bin/env python3
"""couchmix-dev enroll (milestone 020): finding a console that shows a
developer mode code over mDNS, and sending it a public key with the code,
against the console's real enrolling listener (system/couchmix_system/
devmode.py's Enroller) on this machine. The mDNS answers come from a
pretend responder that answers one-shot queries the way avahi does; the
real avahi is system/sim/devmode/run.sh's, in Docker.

  python3 -m unittest discover -s dev/tests -p test_enroll.py -v
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import selectors
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(REPO, "dev", "couchmix-dev")
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))

from couchmix_system import devhelper, devmode  # noqa: E402
from test_devhelper import ECDSA, ED  # noqa: E402

loader = importlib.machinery.SourceFileLoader("couchmix_dev_enroll", TOOL)
spec = importlib.util.spec_from_loader("couchmix_dev_enroll", loader)
cd = importlib.util.module_from_spec(spec)
loader.exec_module(cd)


def name(n):
    return cd.dns_name(n)


def rr(owner, rtype, rdata, compressed_owner=None):
    return (compressed_owner or name(owner)) + struct.pack("!HHIH", rtype, 0x8001, 120, len(rdata)) + rdata


class Responder:
    """A pretend mDNS responder on 127.0.0.1: one console enrolling (or
    several), answered as avahi answers a one-shot query: the PTR with the
    SRV, TXT and A in the additional records, or with only_ptr, the PTR
    alone (the querier asks for the rest)."""

    def __init__(self, consoles, only_ptr=False):
        self.consoles, self.only_ptr = consoles, only_ptr
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.s.bind(("127.0.0.1", 0))
        self.addr = self.s.getsockname()
        self.questions = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                data, peer = self.s.recvfrom(9000)
            except OSError:
                return
            qid, _, qd = struct.unpack("!HHH", data[:6])
            i, qs = 12, []
            for _ in range(qd):
                n, i = cd.dns_read_name(data, i)
                qs.append((n.lower(), struct.unpack("!H", data[i:i + 2])[0]))
                i += 4
            self.questions.append(qs)
            answers, extra = [], []
            for n, t in qs:
                for c in self.consoles:
                    inst = f"{c['name']}.{cd.DEV_SERVICE}"
                    srv = rr(inst, 33, struct.pack("!HHH", 0, 0, c["port"]) + name(c["host"]))
                    txt = rr(inst, 16, b"".join(bytes([len(x)]) + x for x in (b"user=couchmix", b"v=1")))
                    a = rr(c["host"], 1, socket.inet_aton(c["addr"]))
                    if t == 12 and n == cd.DEV_SERVICE:
                        # The PTR's owner by a pointer to the question's name.
                        answers.append(rr(None, 12, name(inst), compressed_owner=b"\xc0\x0c"))
                        if not self.only_ptr:
                            extra += [srv, txt, a]
                    elif t == 33 and n == inst.lower():
                        answers.append(srv)
                    elif t == 1 and n == c["host"].lower():
                        answers.append(a)
            if answers:
                q = data[12:i]
                self.s.sendto(struct.pack("!HHHHHH", qid, 0x8400, qd, len(answers), 0, len(extra)) + q
                              + b"".join(answers + extra), peer)

    def close(self):
        self.s.close()


class Dns(unittest.TestCase):
    def test_a_query(self):
        q = cd.dns_query(0x1234, [(cd.DEV_SERVICE, 12)])
        self.assertEqual(q[:12], bytes.fromhex("123400000001000000000000"))
        self.assertEqual(q[12:], b"\x0d_couchmix-dev\x04_tcp\x05local\x00\x00\x0c\x00\x01")

    def test_garbage_is_nothing(self):
        for junk in (b"", b"\x00" * 11, os.urandom(40), b"\x12\x34\x84\x00\x00\x00\x00\x01\x00\x00\x00\x00\xc0\x0c"):
            self.assertIsInstance(cd.dns_records(junk), list)

    def test_one_console_in_one_answer(self):
        r = Responder([{"name": "Couchmix on couchmix", "host": "couchmix.local", "addr": "192.168.1.40",
                        "port": 7979}])
        self.addCleanup(r.close)
        found = cd.browse(seconds=1.0, dest=r.addr)
        self.assertEqual(found, [{"name": "couchmix on couchmix", "host": "couchmix.local", "port": 7979,
                                  "addrs": ["192.168.1.40"], "txt": {"user": "couchmix", "v": "1"}}])
        self.assertEqual(len(r.questions), 1, "everything in the first answer: no more asked")

    def test_the_rest_asked_for(self):
        r = Responder([{"name": "Couchmix on den", "host": "den.local", "addr": "10.0.0.7", "port": 7979}],
                      only_ptr=True)
        self.addCleanup(r.close)
        found = cd.browse(seconds=1.5, dest=r.addr)
        self.assertEqual([(f["host"], f["addrs"], f["port"]) for f in found], [("den.local", ["10.0.0.7"], 7979)])
        asked = [t for qs in r.questions for _, t in qs]
        self.assertIn(33, asked)
        self.assertIn(1, asked)

    def test_nobody(self):
        r = Responder([])
        self.addCleanup(r.close)
        t0 = time.monotonic()
        self.assertEqual(cd.browse(seconds=0.5, dest=r.addr), [])
        self.assertLess(time.monotonic() - t0, 1.0)


class Console:
    """The console's enrolling listener (devmode.Enroller), on its own
    loop in a thread, adding keys to a temporary authorized_keys."""

    def __init__(self, tmp):
        self.keys = os.path.join(tmp, "authorized_keys")
        self.sel = selectors.DefaultSelector()
        self.timers = []
        self.lock = threading.Lock()
        self.en = devmode.Enroller(self.sel, self.after, lambda k: devhelper.add_key(self.keys, k), lambda: None,
                                   lambda *a, **k: None, "couchmix", "couchmix", port=0, publish=["true"],
                                   bind="127.0.0.1")
        ok, err = self.en.start()
        assert ok, err
        self.running = True
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def after(self, s, fn):
        self.timers.append((time.monotonic() + s, fn))

    def loop(self):
        while self.running:
            with self.lock:
                for key, mask in self.sel.select(0.02):
                    key.data[1](mask)
                now = time.monotonic()
                for t in [t for t in self.timers if t[0] <= now]:
                    self.timers.remove(t)
                    t[1]()

    def close(self):
        self.running = False
        self.thread.join(2)
        self.en.stop(None)


class Enroll(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m20-enroll-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.con = Console(self.tmp)
        self.addCleanup(self.con.close)
        self.pub = os.path.join(self.tmp, "id_ed25519.pub")
        with open(self.pub, "w") as f:
            f.write(ED + "\n")

    def enroll(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cd.main(["enroll", *args])
            except SystemExit as e:
                rc = e.code
        return rc or 0, out.getvalue() + err.getvalue()

    def test_the_key_goes_in(self):
        rc, said = self.enroll(self.con.en.code, "--key", self.pub, "--host", "127.0.0.1",
                               "--port", str(self.con.en.port))
        self.assertEqual(rc, 0, said)
        self.assertIn(devhelper.parse_key(ED).fingerprint(), said)
        self.assertIn("ssh couchmix@127.0.0.1", said)
        with open(self.con.keys) as f:
            self.assertEqual(f.read(), ED + "\n")

    def test_found_over_mdns(self):
        r = Responder([{"name": "Couchmix on couchmix", "host": "couchmix.local", "addr": "127.0.0.1",
                        "port": self.con.en.port}])
        self.addCleanup(r.close)
        real = cd.browse
        cd.browse = lambda seconds=2.0: real(seconds=seconds, dest=r.addr)
        self.addCleanup(setattr, cd, "browse", real)
        code = self.con.en.code
        rc, said = self.enroll(code[:3] + " " + code[3:], "--key", self.pub)
        self.assertEqual(rc, 0, said)
        self.assertIn("ssh couchmix@couchmix.local", said)

    def test_two_consoles_showing_codes(self):
        r = Responder([{"name": "Couchmix on a", "host": "a.local", "addr": "127.0.0.1", "port": 1},
                       {"name": "Couchmix on b", "host": "b.local", "addr": "127.0.0.1", "port": 2}])
        self.addCleanup(r.close)
        real = cd.browse
        cd.browse = lambda seconds=2.0: real(seconds=seconds, dest=r.addr)
        self.addCleanup(setattr, cd, "browse", real)
        rc, said = self.enroll("123456", "--key", self.pub)
        self.assertEqual(rc, 1)
        self.assertIn("a.local", said)
        self.assertIn("--host", said)

    def test_a_wrong_code_says_how_many_tries_are_left(self):
        wrong = f"{(int(self.con.en.code) + 1) % 1_000_000:06d}"
        rc, said = self.enroll(wrong, "--key", self.pub, "--host", "127.0.0.1", "--port", str(self.con.en.port))
        self.assertEqual(rc, 1)
        self.assertIn("2 tries left", said)
        self.assertFalse(os.path.exists(self.con.keys))

    def test_what_isnt_sent(self):
        port = str(self.con.en.port)
        priv = os.path.join(self.tmp, "id_ed25519")
        with open(priv, "w") as f:
            f.write("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n"
                    "-----END OPENSSH PRIVATE KEY-----\n")
        for args, why in ((["12345", "--key", self.pub], "6 digits"),
                          (["123456", "--key", priv], "private key"),
                          (["123456", "--key", os.path.join(self.tmp, "none.pub")], "can't read")):
            rc, said = self.enroll(*args, "--host", "127.0.0.1", "--port", port)
            self.assertEqual(rc, 1, args)
            self.assertIn(why, said)
        self.assertEqual(self.con.en.tries, 3, "nothing reached the console")

    def test_nothing_listening(self):
        port = self.con.en.port
        self.con.close()
        rc, said = self.enroll("123456", "--key", self.pub, "--host", "127.0.0.1", "--port", str(port))
        self.assertEqual(rc, 1)
        self.assertIn("is the code still on its screen", said)

    @unittest.skipIf(shutil.which("ssh-keygen") is None, "no ssh-keygen")
    def test_an_ecdsa_key_from_ssh_keygen(self):
        key = os.path.join(self.tmp, "id_ecdsa")
        subprocess.run(["ssh-keygen", "-q", "-t", "ecdsa", "-N", "", "-C", "me@mac", "-f", key], check=True)
        rc, said = self.enroll(self.con.en.code, "--key", key + ".pub", "--host", "127.0.0.1",
                               "--port", str(self.con.en.port))
        self.assertEqual(rc, 0, said)
        with open(key + ".pub") as f, open(self.con.keys) as g:
            self.assertEqual(g.read(), f.read())
        self.assertTrue(ECDSA)  # (the hand-made one is test_devhelper's)


if __name__ == "__main__":
    unittest.main()
