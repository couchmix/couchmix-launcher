#!/usr/bin/env python3
"""couchmix prepare-card, and couchmix dev's first run: the card's files
on a pretend boot partition (a temporary folder with couchmix-boot.txt),
the pending cards remembered for 30 days, and the pairing a console proves
it holds the card by. The console is a pretend one on 127.0.0.1 that
follows the card protocol (system/couchmix_system/devmode.py's other end)
by its own copy of the formulas, found over the pretend mDNS responder in
test_find: the card's pairing, a reply without the secret, the one TV
found paired with its code, several to choose from, and a fast failure
when no one is at the keyboard or nothing is found.

  python3 -m unittest discover -s dev/tests -p test_card.py -v
"""

import argparse
import contextlib
import hashlib
import hmac
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from test_find import ID, HOST_KEY, Responder, State, cd, console, ed_key

cd.dev_modules()
from kit import card, completion, uninstall  # noqa: E402

CLIENT_KEY = ed_key("this computer", "Couchmix")


def spec_mac(secret, nc, ns, cid, host_key, user):
    msg = b"couchmix-card-v1\n" + nc.encode() + b"\n" + ns.encode() + b"\n" + cid.encode() + b"\n" \
        + host_key.encode() + b"\n" + user.encode()
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def spec_ack(secret, ns):
    return hmac.new(secret, b"couchmix-card-ack-v1\n" + ns.encode(), hashlib.sha256).hexdigest()


class FakeCardConsole:
    """The console's pairing listener, for cards only, as the spec has it:
    the secret the helper moved off the card (None: none), forged replies
    made with another secret, reply2 fields added to message 2, and
    refuse an error every card gets (as not_nearby is, before the card)."""

    def __init__(self, secret, cid=ID, user="couchmix", host_key=HOST_KEY, forge=False, reply2=None, refuse=None):
        self.secret, self.cid, self.user, self.host_key = secret, cid, user, host_key
        self.forge, self.reply2, self.refuse = forge, reply2 or {}, refuse
        self.received, self.acked = [], False
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def close(self):
        self.srv.close()

    def accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def send(self, c, msg):
        c.sendall((json.dumps(msg) + "\n").encode())

    def serve(self, c):
        with c:
            f = c.makefile("rb")
            line = f.readline()
            if not line:
                return
            m = json.loads(line)
            self.received.append(m)
            if self.refuse:
                return self.send(c, {"ok": False, "error": self.refuse})
            if m.get("card") != 1 or not isinstance(m.get("nonce"), str) or len(m["nonce"]) != 64:
                return self.send(c, {"ok": False, "error": "bad_request"})
            secret = self.secret
            if secret is None or m.get("card_id") != hashlib.sha256(secret).hexdigest()[:16]:
                return self.send(c, {"ok": False, "error": "no_card"})
            ns = secrets.token_hex(32)
            mac = spec_mac(os.urandom(32) if self.forge else secret, m["nonce"], ns, self.cid, self.host_key,
                           self.user)
            self.send(c, dict({"ok": True, "id": self.cid, "host_key": self.host_key, "user": self.user,
                               "nonce": ns, "mac": mac}, **self.reply2))
            line = f.readline()
            if not line:
                return
            m = json.loads(line)
            self.received.append(m)
            if hmac.compare_digest(str(m.get("card_ack")), spec_ack(secret, ns)):
                self.secret, self.acked = None, True
                return self.send(c, {"ok": True})
            self.send(c, {"ok": False, "error": "bad_ack"})


class CardState(State):
    def setUp(self):
        super().setUp()
        self.key = os.path.join(self.tmp, "id_ed25519")
        self.boot = os.path.join(self.tmp, "bootfs")
        os.makedirs(self.boot)
        with open(os.path.join(self.boot, card.MARKER), "w") as f:
            f.write("couchmix-boot 1\nThis is a Couchmix console's boot partition.\n")

    def new_card(self, created=None, waited=True):
        secret = os.urandom(32)
        entry = {"card_id": hashlib.sha256(secret).hexdigest()[:16], "secret": secret.hex(),
                 "created": int(time.time() if created is None else created), "label": "bootfs", "key": self.key,
                 "waited": waited}
        card.remember(entry)
        return secret, entry

    def fake(self, secret, **kw):
        f = FakeCardConsole(secret, **kw)
        self.addCleanup(f.close)
        return f

    def responder(self, *consoles, **kw):
        r = Responder(list(consoles), **kw)
        self.addCleanup(r.close)
        self.net(r.addr)
        return r


class Protocol(CardState):
    def test_formulas_match_the_spec(self):
        secret = bytes(range(32))
        self.assertEqual(card.card_id(secret), hashlib.sha256(secret).hexdigest()[:16])
        args = ("a" * 64, "b" * 64, ID, HOST_KEY.rsplit(" ", 1)[0], "couchmix")
        self.assertEqual(card.card_mac(secret, *args), spec_mac(secret, *args))
        self.assertEqual(card.ack_mac(secret, "b" * 64), spec_ack(secret, "b" * 64))

    def test_exchange_pairs_and_acks(self):
        secret, entry = self.new_card()
        f = self.fake(secret)
        seen = []
        got = card.exchange("127.0.0.1", f.port, entry, "laptop", seen.append)
        self.assertTrue(got["acked"] and f.acked)
        self.assertIsNone(f.secret, "the console forgot the secret")
        self.assertEqual((got["id"], got["host_key"], got["user"]), (ID, HOST_KEY, "couchmix"))
        self.assertEqual(seen[0]["id"], ID)
        first = f.received[0]
        self.assertEqual(set(first), {"card", "card_id", "nonce", "name"})
        self.assertEqual((first["card_id"], first["name"]), (entry["card_id"], "laptop"))
        self.assertRegex(first["nonce"], r"^[0-9a-f]{64}$")

    def test_another_card_is_no_card(self):
        secret, _ = self.new_card()
        _, other = self.new_card()
        f = self.fake(secret)
        with self.assertRaises(card.CardMiss):
            card.exchange("127.0.0.1", f.port, other, None)
        self.assertNotIn("name", f.received[0])
        self.assertEqual(f.secret, secret)

    def test_a_reply_without_the_secret_is_never_acked(self):
        secret, entry = self.new_card()
        f = self.fake(secret, forge=True)
        with self.assertRaises(card.CardForged):
            card.exchange("127.0.0.1", f.port, entry, "laptop")
        time.sleep(0.05)
        self.assertEqual(len(f.received), 1, "no card_ack sent")
        self.assertFalse(f.acked)

    def test_what_accept_refuses_is_never_acked(self):
        secret, entry = self.new_card()
        f = self.fake(secret)

        def refuse(r):
            raise cd.Fail("no")
        with self.assertRaises(cd.Fail):
            card.exchange("127.0.0.1", f.port, entry, "laptop", refuse)
        time.sleep(0.05)
        self.assertEqual(len(f.received), 1)

    def test_pending_cards_last_thirty_days(self):
        _, old = self.new_card(created=time.time() - 31 * 86400)
        _, new = self.new_card()
        with open(os.path.join(self.state, "cards.json")) as fh:
            self.assertEqual(len(json.load(fh)["cards"]), 1, "remembering one drops the old")
        self.assertEqual([c["card_id"] for c in card.pending()], [new["card_id"]])
        self.assertEqual(os.stat(os.path.join(self.state, "cards.json")).st_mode & 0o777, 0o600)
        card.forget(new["card_id"])
        self.assertEqual(card.pending(), [])
        del old


class PrepareCard(CardState):
    def args(self, **kw):
        a = dict(boot_dir=self.boot, wifi=None, wifi_hidden=False, wifi_psk_stdin=False, system=False, yes=True)
        a.update(kw)
        return argparse.Namespace(**a)

    def prepare(self, stdin="", **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            rc = card.prepare_card(self.args(**kw), "couchmix", lambda: (CLIENT_KEY, self.key))
        return rc, out.getvalue()

    def read(self, name):
        with open(os.path.join(self.boot, name), "rb") as f:
            return f.read()

    def test_writes_the_key_and_a_secret_and_remembers_the_card(self):
        rc, out = self.prepare()
        self.assertEqual(rc, 0)
        self.assertEqual(self.read(card.PUB), CLIENT_KEY.encode() + b"\n")
        text = self.read(card.SECRET).decode()
        self.assertRegex(text, r"^[0-9a-f]{64}\n$")
        secret = bytes.fromhex(text.strip())
        [entry] = card.pending()
        self.assertEqual(entry["card_id"], hashlib.sha256(secret).hexdigest()[:16])
        self.assertEqual((entry["secret"], entry["label"], entry["key"]), (secret.hex(), "bootfs", self.key))
        self.assertFalse(os.path.exists(os.path.join(self.boot, card.WIFI)))
        self.assertFalse(os.path.exists(os.path.join(self.boot, card.SYSTEM)))
        self.assertEqual(sorted(os.listdir(self.boot)), sorted([card.MARKER, card.PUB, card.SECRET]))
        self.assertIn("Eject it", out)
        self.assertIn("couchmix dev", out)

    def test_wifi_and_system(self):
        rc, _ = self.prepare(stdin="hunter2hunter2\n", wifi="Home ☕", wifi_psk_stdin=True, system=True,
                             wifi_hidden=True)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.read(card.WIFI)), {"ssid": "Home ☕", "psk": "hunter2hunter2",
                                                            "hidden": True})
        self.assertEqual(self.read(card.SYSTEM), b"")
        rc, _ = self.prepare(stdin="\n", wifi="Cafe", wifi_psk_stdin=True)
        self.assertEqual(json.loads(self.read(card.WIFI)), {"ssid": "Cafe", "psk": None, "hidden": False})

    def test_wifi_is_checked_as_strictly_as_the_console_does(self):
        for ssid, psk in (("", None), ("x" * 33, None), ("é" * 17, None), ("a\nb", None), ("ok", "short"),
                          ("ok", "x" * 64), ("ok", "pass\tword"), ("ok", "é" * 10)):
            with self.subTest(ssid=ssid, psk=psk), self.assertRaises(cd.Fail):
                card.wifi_entry(ssid, psk)
        self.assertEqual(card.wifi_entry("ok", "AB" * 32)["psk"], "ab" * 32)
        self.assertEqual(card.wifi_entry("x" * 32, "p" * 63)["psk"], "p" * 63)
        rc = None
        with self.assertRaises(cd.Fail):
            rc, _ = self.prepare(stdin="short\n", wifi="Home", wifi_psk_stdin=True)
        self.assertIsNone(rc)
        self.assertFalse(os.path.exists(os.path.join(self.boot, card.SECRET)), "nothing written")

    def test_a_password_never_comes_from_the_command_line(self):
        with self.assertRaisesRegex(cd.Fail, "wifi-psk-stdin"):
            self.prepare(wifi="Home")  # stdin isn't a terminal: no prompt

    def test_asks_first_unless_yes(self):
        with self.assertRaisesRegex(cd.Fail, "--yes"):
            self.prepare(yes=False)
        tty = mock.Mock(isatty=lambda: True)
        with mock.patch.object(sys, "stdin", tty), mock.patch("builtins.input", return_value="n"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            card.prepare_card(self.args(yes=False, system=True), "couchmix", lambda: (CLIENT_KEY, self.key))
        self.assertIn("passwordless sudo", out.getvalue())
        self.assertIn("Nothing written", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.boot, card.PUB)))

    def test_preparing_again_replaces_the_card(self):
        self.prepare()
        [first] = card.pending()
        self.prepare()
        [second] = card.pending()
        self.assertNotEqual(first["card_id"], second["card_id"])
        self.assertEqual(self.read(card.SECRET).decode().strip(), second["secret"])

    def test_finds_the_mounted_card_by_its_marker(self):
        other = os.path.join(self.tmp, "USB")
        os.makedirs(other)
        fake = os.path.join(self.tmp, "fake")
        os.makedirs(fake)
        with open(os.path.join(fake, card.MARKER), "w") as f:
            f.write("couchmix-boot 2\n")
        self.assertEqual(card.find_boot([other, self.boot, fake, self.boot]), [self.boot])
        with mock.patch.object(card, "mount_points", return_value=[other, self.boot]):
            rc, _ = self.prepare(boot_dir=None)
        self.assertEqual(rc, 0)
        with mock.patch.object(card, "mount_points", return_value=[other]), \
                self.assertRaisesRegex(cd.Fail, "No Couchmix boot partition"):
            self.prepare(boot_dir=None)
        second = os.path.join(self.tmp, "bootfs 2")
        os.makedirs(second)
        with open(os.path.join(second, card.MARKER), "wb") as f:
            f.write(b"couchmix-boot 1\r\n")
        with mock.patch.object(card, "mount_points", return_value=[self.boot, second]), \
                self.assertRaisesRegex(cd.Fail, "More than one") as e:
            self.prepare(boot_dir=None)
        self.assertIn(second, str(e.exception))

    def test_yes_never_writes_a_folder_that_isnt_a_boot_partition(self):
        stray = os.path.join(self.tmp, "here")
        os.makedirs(stray)
        made = []
        with mock.patch.object(sys, "stdin", io.StringIO("hunter2hunter2\n")), \
                self.assertRaisesRegex(cd.Fail, "no couchmix-boot.txt"):
            card.prepare_card(self.args(boot_dir=stray, wifi="Home", wifi_psk_stdin=True), "couchmix",
                              lambda: made.append(1) or (CLIENT_KEY, self.key))
        self.assertEqual((os.listdir(stray), made, card.pending()), ([], [], []), "nothing written, no key made")
        tty = mock.Mock(isatty=lambda: True)
        with mock.patch.object(sys, "stdin", tty), mock.patch("builtins.input", return_value="y"), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            card.prepare_card(self.args(boot_dir=stray, yes=False), "couchmix", lambda: (CLIENT_KEY, self.key))
        self.assertIn("It has no couchmix-boot.txt", out.getvalue())
        self.assertIn(card.SECRET, os.listdir(stray), "asked, and told yes")

    def test_a_root_partitions_boot_folder_isnt_a_card(self):
        """Before the COUCHMIX partition, a ROCK 5C card kept /boot in its
        ext4 root: such a folder (marked or not) isn't looked for."""
        root = os.path.join(self.tmp, "media", "armbi_root")
        os.makedirs(os.path.join(root, "boot"))
        os.rename(os.path.join(self.boot, card.MARKER), os.path.join(root, "boot", card.MARKER))
        self.assertEqual(card.find_boot([root]), [])

    def test_mount_points(self):
        mounts = os.path.join(self.tmp, "mounts")
        with open(mounts, "w") as f:
            f.write("/dev/sda1 / ext4 rw 0 0\n"
                    "/dev/sda2 /boot/efi vfat rw 0 0\n"
                    "/dev/sdb1 /mnt/my\\040card vfat rw 0 0\n"
                    "/dev/sdb2 /mnt/root ext4 rw 0 0\n"
                    "C:\\134 /mnt/c 9p rw 0 0\n")
        points = card.mount_points("linux", mounts, "nobody-here")
        self.assertIn("/mnt/my card", points)
        self.assertIn("/mnt/c", points)
        for gone in ("/", "/boot/efi", "/mnt/root"):
            self.assertNotIn(gone, points)

    def test_cli_wiring(self):
        with mock.patch.object(card, "prepare_card", return_value=0) as run, \
                mock.patch.object(cd, "pair_key", return_value=(CLIENT_KEY, self.key + ".pub", self.key)):
            self.assertEqual(cd.main(["prepare-card", self.boot, "--system", "--yes"]), 0)
            args, command, key = run.call_args.args
            self.assertEqual(key(), (CLIENT_KEY, self.key))
        self.assertEqual((args.boot_dir, args.system, args.yes, command), (self.boot, True, True, cd.COMMAND))

    def test_completion_offers_folders_for_the_boot_partition(self):
        parser = argparse.ArgumentParser(prog="couchmix")
        commands = cd.Commands(parser)
        s = commands.add_parser("prepare-card", help="x")
        s.add_argument("boot_dir", nargs="?", metavar="BOOT_DIR")
        spec = completion.introspect_parser(parser, commands, ())
        self.assertEqual(spec.commands[0].positionals[0].kind, "dir")

    def test_uninstall_removes_pending_cards_through_a_linked_folder(self):
        self.new_card()
        real = os.path.join(self.tmp, "dotfiles-config")
        os.rename(self.state, real)
        os.symlink(real, self.state)
        from pathlib import Path
        plan = uninstall.UninstallPlan(install_dir=Path(self.tmp) / "install", config_dir=Path(self.state))
        self.assertIn("Pending cards", uninstall.format_plan(plan))
        uninstall.execute_uninstall(plan)
        self.assertFalse(os.path.lexists(self.state))
        self.assertFalse(os.path.exists(os.path.join(real, "cards.json")))


class FirstRun(CardState):
    """dev_target with nothing chosen: no --console, no default console."""

    def setUp(self):
        super().setUp()
        real = cd.discover
        for target, value in ((cd, ("FIRST_LOOK_S", 0.4)), (cd.socket, ("gethostname", lambda: "laptop")),
                              (cd, ("discover", lambda **kw: real(**dict(kw, seconds=min(kw.get("seconds", 2.0),
                                                                                         0.4)))))):
            p = mock.patch.object(target, *value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"COUCHMIX_CONSOLE": ""})
        env.start()
        self.addCleanup(env.stop)

    def target(self, answers=None, tty=False):
        stdin = mock.Mock(isatty=lambda: tty)
        asked = []

        def ask(prompt):
            asked.append(prompt)
            if not answers:
                raise AssertionError(f"asked {prompt!r}")
            return answers.pop(0)
        out, err = io.StringIO(), io.StringIO()
        try:
            with mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.input", ask), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                return cd.dev_target(argparse.Namespace(console=None), argparse.Namespace(cfg={}))
        finally:
            self.out, self.err, self.asked = out.getvalue(), err.getvalue(), asked

    def no_tv(self, answers=None, tty=False):
        """What the first run fails with: there's no TV to play on."""
        with self.assertRaisesRegex(cd.Fail, "No Couchmix TV is paired. Playtest in your engine on the desktop; "
                                    "to run it on a TV: .* prepare-card .* or .* pair") as failed:
            self.target(answers, tty)
        return str(failed.exception)

    def test_the_card_pairs_by_itself(self):
        secret, entry = self.new_card()
        f = self.fake(secret)
        self.responder(console(state="setup", addr="127.0.0.1", port=f.port, name="Living room"))
        t = self.target()
        self.assertIsInstance(t, cd.PinnedConsole)
        self.assertEqual((t.id, t.key, t.user, t.addr), (ID, self.key, "couchmix", "127.0.0.1"))
        self.assertTrue(f.acked)
        self.assertEqual(f.received[0]["name"], "laptop")
        store = cd.load_consoles()
        self.assertEqual(store["default"], ID)
        self.assertEqual(store["consoles"][ID]["name"], "Living room")
        self.assertEqual(store["consoles"][ID]["port"], f.port)
        self.assertEqual(cd.read_pins()[ID], HOST_KEY.rsplit(" ", 1)[0])
        self.assertEqual(card.pending(), [])
        self.assertIn("by the card", self.out)
        self.assertEqual(self.asked, [])

    def test_a_console_without_the_secret_isnt_paired(self):
        secret, _ = self.new_card()
        f = self.fake(secret, forge=True)
        self.responder(console(addr="127.0.0.1", port=f.port))
        self.no_tv()
        self.assertIn("without knowing its secret", self.err)
        self.assertEqual(cd.read_pins(), {})
        self.assertEqual(len(card.pending()), 1)

    def test_a_simulator_isnt_paired_by_a_card(self):
        secret, _ = self.new_card()
        f = self.fake(secret, reply2={"sim": True, "ssh_port": 2222})
        self.responder(console(addr="127.0.0.1", port=f.port))
        self.no_tv()
        self.assertIn("is a simulator: the simulator was removed", self.err)
        self.assertFalse(f.acked)
        self.assertEqual(cd.load_consoles()["consoles"], {})

    def test_waits_once_for_a_new_cards_console(self):
        secret, _ = self.new_card(waited=False)
        f = self.fake(secret)
        self.responder(console(addr="127.0.0.1", port=f.port), mute_until=time.monotonic() + 1.0)
        t = self.target(tty=True)
        self.assertIsInstance(t, cd.PinnedConsole)
        self.assertIn("Waiting for the console", self.out)

    def test_doesnt_wait_twice(self):
        self.new_card(waited=False)
        self.responder()
        with mock.patch.object(cd, "CARD_WAIT_S", 0.5):
            self.no_tv(tty=True)
        self.assertIn("didn't answer", self.err)
        self.assertTrue(card.pending()[0]["waited"])
        started = time.monotonic()
        self.no_tv(tty=True)
        self.assertLess(time.monotonic() - started, 2 * 0.4 + 1.5)
        self.assertNotIn("Waiting", self.out)

    def test_the_one_tv_found_pairs_with_the_code_on_the_tv(self):
        self.responder(console(name="Living room", addr="127.0.0.1"))
        paired = []

        def pair_begin(args):
            paired.append(args)
            self.remember(addrs=["127.0.0.1"])
        with mock.patch.object(cd, "pair_begin", pair_begin):
            t = self.target([], tty=True)
        self.assertIsInstance(t, cd.PinnedConsole)
        self.assertEqual(self.asked, [], "no question before the pairing")
        self.assertEqual(paired[0].console, ID)
        self.assertEqual(paired[0].found["addrs"], ["127.0.0.1"], "paired where it was found, not looked for again")

    def test_several_are_a_numbered_choice(self):
        other = "bbbbbbbbbbbb"
        self.responder(console(name="Living room", addr="127.0.0.1"),
                       console(other, name="Den", host="den.local", addr="127.0.0.2"))
        with self.assertRaisesRegex(cd.Fail, "select one of the listed TV numbers"):
            self.target(["7"], tty=True)
        self.assertEqual(self.asked, ["Select a TV by number: "])
        self.assertIn("  2. ", self.out)
        self.assertNotIn("simulator", self.out)

    def test_several_choose_one(self):
        other = "bbbbbbbbbbbb"
        self.responder(console(name="Living room", addr="127.0.0.1"),
                       console(other, name="Den", host="den.local", addr="127.0.0.2"))
        with mock.patch.object(cd, "pair_begin", lambda args: self.remember(args.console, addrs=["127.0.0.2"])):
            t = self.target(["2"], tty=True)
        listed = [line.split("(")[-1].rstrip(")") for line in self.out.splitlines() if line.startswith("  ")]
        self.assertEqual(sorted(listed), sorted([ID, other]))
        self.assertEqual(t.id, listed[1])

    def test_a_chosen_console_doesnt_look(self):
        with mock.patch.object(cd, "discover", side_effect=AssertionError("looked")):
            for args, cfg in ((argparse.Namespace(console="couchmix@tv.local"), {}),
                              (argparse.Namespace(console=None), {"console": "couchmix@tv.local"})):
                t = cd.dev_target(args, argparse.Namespace(cfg=cfg))
                self.assertEqual((type(t), t.host), (cd.Console, "couchmix@tv.local"))

    def test_a_console_that_cant_pair_in_first_time_setup_says_so(self):
        # One that can pair during the setup says dev: setup is one that can't.
        self.responder(console(state="setup", addr="127.0.0.1"))
        [c] = cd.discover(seconds=0.4, auto=False)[0]
        self.assertEqual(c["next"], "finish_setup")
        self.assertIn("it's in first-time setup: finish that on the TV first", self.no_tv([], tty=True))
        self.assertEqual(self.asked, [])

    def test_the_only_paired_tv_becomes_the_default(self):
        # Its default forgotten, or the old default a simulator: no look,
        # no NO_TV, keyboard or not.
        self.remember(addrs=["127.0.0.1"], default=False)
        with mock.patch.object(cd, "discover", side_effect=AssertionError("looked")):
            t = self.target()
        self.assertEqual((type(t), t.id), (cd.PinnedConsole, ID))
        self.assertEqual(cd.load_consoles()["default"], ID)
        self.assertIn("the only paired TV, is the default console now", self.err)

    def test_several_paired_tvs_and_no_default_say_use(self):
        other = "bbbbbbbbbbbb"
        self.remember(addrs=["127.0.0.1"], default=False)
        self.remember(other, addrs=["127.0.0.2"], default=False, name="Den")
        for tty in (False, True):
            with self.subTest(tty=tty), mock.patch.object(cd, "discover", side_effect=AssertionError("looked")), \
                    self.assertRaisesRegex(cd.Fail, f"2 TVs are paired but none is the default: .*use ID, "
                                           f"or --console ID \\({ID}, {other}\\)"):
                self.target(tty=tty)
        self.assertIsNone(cd.load_consoles()["default"])

    def test_a_pairing_that_fails_says_why(self):
        self.responder(console(name="Living room", addr="127.0.0.1"))
        refused = cd.pair_error({"ok": False, "error": "in_setup"})
        with mock.patch.object(cd, "pair_begin", side_effect=refused), \
                self.assertRaisesRegex(cd.Fail, "The console is still in first-time setup"):
            self.target([], tty=True)

    def test_nobody_at_the_keyboard_and_no_card_doesnt_look(self):
        self.responder(console(addr="127.0.0.1"))
        with mock.patch.object(cd, "discover", side_effect=AssertionError("looked")):
            started = time.monotonic()
            self.no_tv()
        self.assertLess(time.monotonic() - started, 0.3)

    def test_a_card_ends_the_look_at_the_first_answer(self):
        secret, _ = self.new_card()
        f = self.fake(secret)
        self.responder(console(addr="127.0.0.1", port=f.port))
        with mock.patch.object(cd, "FIRST_LOOK_S", 5.0):
            started = time.monotonic()
            t = self.target()
        self.assertIsInstance(t, cd.PinnedConsole)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_without_a_card_it_looks_once(self):
        self.responder(console(addr="127.0.0.1"))
        look = mock.Mock(wraps=cd.discover)
        with mock.patch.object(cd, "discover", look), \
                mock.patch.object(cd, "pair_begin", lambda args: self.remember(addrs=["127.0.0.1"])):
            self.target([], tty=True)
        self.assertEqual(look.call_count, 1)
        self.assertNotIn("auto", look.call_args.kwargs, "the whole look: a sweep too, when mDNS finds nothing")

    def test_a_console_that_refuses_the_card_says_why(self):
        secret, _ = self.new_card(waited=False)
        f = self.fake(secret, refuse="not_nearby")
        self.responder(console(addr="127.0.0.1", port=f.port))
        with mock.patch.object(cd, "CARD_WAIT_S", 1.0), \
                mock.patch.object(cd, "pair_begin", lambda args: self.remember(addrs=["127.0.0.1"])):
            t = self.target([], tty=True)  # then the code on the TV
        self.assertEqual(t.id, ID)
        self.assertEqual(self.err.count("only pairs with a computer on its own network"), 1, self.err)
        self.assertIn("It didn't pair", self.err)
        self.assertEqual(len(f.received), 1, "a refusal isn't asked again")

    def test_a_console_from_before_cards_says_so(self):
        secret, _ = self.new_card()
        f = self.fake(secret, refuse="bad_request")
        self.responder(console(addr="127.0.0.1", port=f.port))
        self.no_tv()
        self.assertIn("from before cards", self.err)

    def test_the_console_keeps_the_card_until_this_computer_has_remembered_it(self):
        secret, entry = self.new_card()
        f = self.fake(secret)
        c = {"id": ID, "name": "Living room", "addrs": ["127.0.0.1"], "port": f.port, "state": "dev"}
        errors = {}
        with mock.patch.object(cd, "save_consoles", side_effect=cd.Fail("disk full")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(cd.try_cards([entry], [c], "laptop", set(), errors))
        self.assertEqual(f.secret, secret, "not acked: the card still works")
        self.assertIn("disk full", errors[ID][0])
        with contextlib.redirect_stdout(io.StringIO()):
            t = cd.try_cards([entry], [c], "laptop", set(), {})
        self.assertEqual(t.id, ID)
        self.assertTrue(f.acked)

    def test_non_ascii_mac_is_forged_not_type_error(self):
        secret, entry = self.new_card()
        f = self.fake(secret, reply2={"mac": "é" * 64})
        with self.assertRaises(card.CardForged):
            card.exchange("127.0.0.1", f.port, entry, "laptop")
        c = {"id": ID, "name": "Living room", "addrs": ["127.0.0.1"], "port": f.port, "state": "dev"}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertIsNone(cd.try_cards([entry], [c], "laptop", set(), {}))
        self.assertIn("without knowing its secret", err.getvalue())

    def test_unwaited_card_pairs_even_when_default_console_exists(self):
        old_id = "bbbbbbbbbbbb"
        self.remember(old_id, addrs=["127.0.0.2"], default=True, name="Old TV")
        secret, _ = self.new_card(waited=False)
        f = self.fake(secret)
        self.responder(console(addr="127.0.0.1", port=f.port, name="Reflashed\x1b[2J TV"))
        t = self.target()
        self.assertEqual(t.id, ID)
        self.assertEqual(cd.load_consoles()["default"], ID)
        self.assertNotIn("\x1b", self.out)
        self.assertFalse(os.path.exists(os.path.join(self.state, "cards.json")))

    def test_conflict_falls_through_spoofed_ip_and_saves_only_verified_ip(self):
        secret, entry = self.new_card()
        real = self.fake(secret)
        # First address is an unreachable/wrong IP (port not matching or wrong secret).
        # Use a forged responder on the same port? Simulate by pointing first addr to a closed/refusing peer
        # via a second fake with forged MAC by patching card.exchange for the spoofed IP.
        spoof_ip = "192.0.2.9"
        real_exchange = card.exchange

        def routed(addr, port, e, name, accept=lambda r: None, timeout=10.0):
            if addr == spoof_ip:
                raise card.CardForged("spoofed")
            return real_exchange(addr, port, e, name, accept, timeout)

        c = {"id": ID, "name": "Living room", "addrs": [spoof_ip, "127.0.0.1"], "port": real.port,
             "state": "dev", "conflict": True}
        with mock.patch.object(card, "exchange", routed), contextlib.redirect_stdout(io.StringIO()):
            t = cd.card_pair(c, entry, "laptop")
        self.assertEqual(t.id, ID)
        self.assertEqual(cd.load_consoles()["consoles"][ID]["addrs"], ["127.0.0.1"])

    def test_wifi_psk_stdin_eof_is_rejected(self):
        out = io.StringIO()
        args = argparse.Namespace(boot_dir=self.boot, wifi="Home", wifi_hidden=False,
                                  wifi_psk_stdin=True, system=False, yes=True)
        with contextlib.redirect_stdout(out), mock.patch.object(sys, "stdin", io.StringIO("")), \
                self.assertRaisesRegex(cd.Fail, "no Wi-Fi password given"):
            card.prepare_card(args, "couchmix", lambda: (CLIENT_KEY, self.key))
        self.assertFalse(os.path.exists(os.path.join(self.boot, card.WIFI)))


if __name__ == "__main__":
    unittest.main()
