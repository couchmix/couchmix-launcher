#!/usr/bin/env python3
"""Developer mode's root helper (couchmix_system/devhelper.py, milestone
020), as far as it goes without root: which public keys it takes, the key
added to authorized_keys and nothing lost, the sudo rule visudo checks, and
on, off, extras and boot over a pretend root filesystem with every command
recorded, a console setup.sh set up (or whose user can sudo) left as it is.
The real thing, root and all, is system/sim/devmode/run.sh's, in Docker.

Standard library only (ssh-keygen and visudo where there are some):

  python3 -m unittest tests.test_devhelper      (from system/)
"""

import base64
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_system import devhelper  # noqa: E402
from couchmix_system.devhelper import Failed, Helper, Paths, Refused, parse_key  # noqa: E402

SSH_KEYGEN = shutil.which("ssh-keygen")
VISUDO = shutil.which("visudo") or ("/usr/sbin/visudo" if os.path.exists("/usr/sbin/visudo") else None)


def wire(*fields):
    return b"".join(len(f).to_bytes(4, "big") + f for f in fields)


def line(*fields, kind=None, comment="me@mac"):
    kind = kind or fields[0].decode()
    return f"{kind} {base64.b64encode(wire(*fields)).decode()} {comment}".strip()


ED = line(b"ssh-ed25519", bytes(range(32)))
ECDSA = line(b"ecdsa-sha2-nistp256", b"nistp256", b"\x04" + bytes(64))
RSA = line(b"ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc3" * 256)  # 2048 bits


def keygen(tmp, kind, bits=None):
    path = os.path.join(tmp, f"id_{kind}{bits or ''}")
    subprocess.run([SSH_KEYGEN, "-q", "-t", kind, *(["-b", str(bits)] if bits else []), "-N", "", "-C",
                    f"{kind}@test", "-f", path], check=True)
    with open(path + ".pub") as f:
        return f.read().strip(), path


class Keys(unittest.TestCase):
    def test_ed25519_ecdsa_and_rsa(self):
        for text, kind in ((ED, "ssh-ed25519"), (ECDSA, "ecdsa-sha2-nistp256"), (RSA, "ssh-rsa")):
            k = parse_key(text)
            self.assertEqual((k.kind, k.comment), (kind, "me@mac"))
            self.assertEqual(k.line(), text, "written as it was, when it was clean")

    @unittest.skipIf(SSH_KEYGEN is None, "no ssh-keygen")
    def test_real_keys_and_their_fingerprints(self):
        tmp = tempfile.mkdtemp(prefix="m20-keys-")
        self.addCleanup(shutil.rmtree, tmp)
        for kind, bits in (("ed25519", None), ("ecdsa", 256), ("ecdsa", 384), ("ecdsa", 521), ("rsa", 3072)):
            text, path = keygen(tmp, kind, bits)
            k = parse_key(text + "\n")
            self.assertEqual(k.line(), text)
            fp = subprocess.run([SSH_KEYGEN, "-lf", path + ".pub"], capture_output=True, text=True).stdout.split()[1]
            self.assertEqual(k.fingerprint(), fp, kind)

    def test_what_isnt_a_plain_public_key(self):
        bad = {
            "": "no key",
            "   ": "no key",
            'command="rm -rf /" ' + ED: "not an ed25519",  # options before it
            "from=\"10.0.0.1\" " + ED: "not an ed25519",
            ED.replace("ssh-ed25519", "ssh-dss"): "not an ed25519",
            line(b"sk-ssh-ed25519@openssh.com", bytes(32), b"ssh:"): "not an ed25519",  # a hardware key
            line(b"ssh-ed25519-cert-v01@openssh.com", bytes(32)): "not an ed25519",  # a certificate
            "ssh-ed25519": "no key after",
            "ssh-ed25519 !!!!": "base64",
            "ssh-ed25519 QUJD": "cut short",  # "ABC"
            line(b"ssh-rsa", bytes(range(32)), kind="ssh-ed25519"): "doesn't match",
            line(b"ssh-ed25519", bytes(31)): "not an ed25519 key",
            line(b"ssh-ed25519", bytes(32), b"more"): "not an ed25519 key",
            line(b"ecdsa-sha2-nistp256", b"nistp384", b"\x04" + bytes(64)): "not an ECDSA",
            line(b"ecdsa-sha2-nistp256", b"nistp256", b"\x02" + bytes(32)): "not an ECDSA",
            line(b"ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc3" * 128): "1024 bits",
            line(b"ssh-rsa", b"\x01\x00\x00", b"\x00" + b"\xc3" * 256): "not an RSA",  # even e
            ED + "\nssh-ed25519 AAAA": "control characters",
            ED.replace(" me@mac", " me\x1b[2J@mac"): "control characters",
            "ssh-ed25519 " + "A" * 20000: "too long",
        }
        for text, why in bad.items():
            with self.assertRaises(ValueError, msg=repr(text[:60])) as e:
                parse_key(text)
            self.assertIn(why, str(e.exception), repr(text[:60]))

    def test_the_comment_is_cleaned(self):
        k = parse_key(ED.replace("me@mac", "me@mac   and a café ☕ " + "x" * 200))
        self.assertTrue(k.comment.startswith("me@mac   and a caf"), k.comment)
        self.assertLessEqual(len(k.comment), devhelper.COMMENT_MAX)
        self.assertTrue(all(0x20 <= ord(c) < 0x7f for c in k.comment))
        self.assertEqual(parse_key(ED.rsplit(" ", 1)[0]).comment, "")
        self.assertEqual(parse_key("\t" + ED + "  \r\n").line(), ED)


class AuthorizedKeys(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="m20-home-")
        self.addCleanup(shutil.rmtree, self.home)
        self.path = os.path.join(self.home, ".ssh", "authorized_keys")

    def read(self):
        with open(self.path, "rb") as f:
            return f.read()

    def test_a_new_file_and_its_directory(self):
        self.assertTrue(devhelper.add_key(self.path, parse_key(ED)))
        self.assertEqual(self.read(), ED.encode() + b"\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode), 0o700)
        self.assertEqual(devhelper.count_keys(self.path), 1)

    def test_whats_there_is_kept_byte_for_byte(self):
        os.makedirs(os.path.dirname(self.path), mode=0o700)
        old = b'# mine\nfrom="10.0.0.0/8" ' + RSA.encode() + b"\n\nssh-ed25519 AAAAbroken old"  # no newline at the end
        with open(self.path, "wb") as f:
            f.write(old)
        self.assertTrue(devhelper.add_key(self.path, parse_key(ECDSA)))
        self.assertEqual(self.read(), old + b"\n" + ECDSA.encode() + b"\n")
        self.assertEqual(devhelper.count_keys(self.path), 3, "the option line and the broken one count too")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.path))], ["authorized_keys"], "no leftovers")

    def test_a_key_thats_there_already_isnt_added_again(self):
        devhelper.add_key(self.path, parse_key(ED))
        self.assertFalse(devhelper.add_key(self.path, parse_key(ED.replace("me@mac", "another comment"))))
        self.assertEqual(self.read(), ED.encode() + b"\n")


@unittest.skipIf(VISUDO is None, "no visudo")
class Sudoers(unittest.TestCase):
    def test_visudo_takes_the_rule(self):
        tmp = tempfile.mkdtemp(prefix="m20-sudo-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(tmp, "couchmix-dev")
        with open(path, "w") as f:
            f.write(devhelper.sudoers_text("couchmix"))
        os.chmod(path, 0o440)
        r = subprocess.run([VISUDO, "-cf", path], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("couchmix ALL=(ALL:ALL) NOPASSWD: ALL\n", devhelper.sudoers_text("couchmix"))


class Run:
    """subprocess.run's stand-in: records every command, answers from
    replies ({first words: (rc, out, err)}), and keeps a pretend dpkg."""

    def __init__(self, installed=("openssh-server", "sudo")):
        self.calls = []
        self.replies = {}
        self.dpkg = set(installed)
        self.apt_brings = {"iperf3": ["iperf3", "libiperf0"], "evtest": ["evtest"], "python3-venv": ["python3-venv"]}

    def __call__(self, args, **kw):
        self.calls.append(list(args))
        for n in (3, 2, 1):
            if tuple(args[:n]) in self.replies:
                rc, out, err = self.replies[tuple(args[:n])]
                return subprocess.CompletedProcess(args, rc, out, err)
        if args[0] == "dpkg-query":
            return subprocess.CompletedProcess(args, 0, "".join(f"{p} ii \n" for p in sorted(self.dpkg)), "")
        if args[:2] == ["apt-get", "install"]:
            for p in args[2:]:
                self.dpkg.update(self.apt_brings.get(p, [p]) if not p.startswith("-") else [])
        if args[:2] == ["apt-get", "purge"]:
            self.dpkg -= set(args[2:])
        return subprocess.CompletedProcess(args, 0, "", "")

    def ran(self, *prefix):
        return [c for c in self.calls if c[:len(prefix)] == list(prefix)]


class HelperBase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="m20-root-")
        self.addCleanup(shutil.rmtree, self.root)
        self.paths = Paths(self.root)
        self.me = pwd.getpwuid(os.getuid()).pw_name
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        self.run = Run()
        self.said = []
        self.groups = []  # the sudo group's members

    def helper(self):
        self.slept = []
        h = Helper(self.paths, run=self.run, user=self.me, as_user=lambda fn: fn(), groups=self.groups,
                   out=self.said.append, clock=lambda: 1_790_000_000, sleep=self.slept.append)
        h.home = lambda: self.home
        return h

    def keys(self):
        return os.path.join(self.home, ".ssh", "authorized_keys")

    def exists(self, path):
        return os.path.exists(path)

    def state(self):
        with open(self.paths.state) as f:
            return json.load(f)

    def mark(self):
        os.makedirs(os.path.dirname(self.paths.marker), exist_ok=True)
        with open(self.paths.marker, "w") as f:
            f.write("# setup.sh\n")


class On(HelperBase):
    def test_on_writes_ssh_and_sudo_and_starts_the_extras(self):
        self.assertEqual(self.helper().on(), "on")
        with open(self.paths.sshd_conf) as f:
            conf = f.read()
        for want in ("PasswordAuthentication no", "KbdInteractiveAuthentication no", "PermitRootLogin no",
                     f"AllowUsers {self.me}", "AuthenticationMethods publickey"):
            self.assertIn(want + "\n", conf)
        self.assertNotIn("AuthorizedKeysFile", conf, "as usual")
        self.assertTrue(os.path.basename(self.paths.sshd_conf).startswith("00-"), "first, so its values win")
        with open(self.paths.sudoers) as f:
            self.assertIn(f"{self.me} ALL=(ALL:ALL) NOPASSWD: ALL\n", f.read())
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.sudoers).st_mode), 0o440)
        visudo = self.run.ran("visudo")
        self.assertEqual(len(visudo), 1)
        self.assertTrue(os.path.basename(visudo[0][2]).startswith("."), "checked as a dot file sudo skips")
        self.assertEqual([n for n in os.listdir(os.path.dirname(self.paths.sudoers))], ["couchmix-dev"])
        self.assertEqual(self.run.ran("systemctl"),
                         [["systemctl", "enable", "ssh.service"], ["systemctl", "reload-or-restart", "ssh.service"],
                          ["systemctl", "start", "--no-block", "couchmix-devmode@extras.service"]])
        self.assertLess(self.run.calls.index(["sshd", "-t"]),
                        self.run.calls.index(["systemctl", "enable", "ssh.service"]))
        s = self.state()
        self.assertEqual((s["on"], s["how"], s["since"], s["extras"]["state"]),
                         (True, "ui", 1_790_000_000, "installing"))
        self.assertEqual(stat.S_IMODE(os.stat(self.paths.state).st_mode), 0o644, "couchmix-system reads it")

    def test_sshd_refusing_its_config_leaves_it_all_off(self):
        self.run.replies[("sshd", "-t")] = (255, "", "line 9: Bad configuration option: Nope")
        with self.assertRaises(Failed) as e:
            self.helper().on()
        self.assertIn("Bad configuration option", str(e.exception))
        self.assertFalse(self.exists(self.paths.sshd_conf))
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertEqual(self.run.ran("systemctl", "enable"), [])
        self.assertFalse(self.helper().status()["on"])

    def test_visudo_refusing_leaves_no_rule_and_no_ssh(self):
        self.run.replies[("visudo",)] = (1, "", "syntax error")
        with self.assertRaises(Failed):
            self.helper().on()
        self.assertFalse(self.exists(self.paths.sudoers))
        self.assertFalse(self.exists(self.paths.sshd_conf))
        self.assertIn(["systemctl", "disable", "--now", "ssh.service"], self.run.calls)
        self.assertEqual(os.listdir(os.path.dirname(self.paths.sudoers)), [], "nor the file it checked")

    def test_on_again_keeps_its_since_and_doesnt_install_twice(self):
        self.helper().on()
        s = self.state()
        s["extras"] = {"state": "installed", "packages": ["iperf3"], "rules": ["uhid"], "venv": True}
        self.helper().save(s)
        self.run.calls.clear()
        self.helper().on(how="boot")
        s = self.state()
        self.assertEqual((s["how"], s["since"], s["extras"]["state"]), ("ui", 1_790_000_000, "installed"))
        self.assertEqual(self.run.ran("systemctl", "start"), [])

    def test_a_setup_sh_console_is_left_as_it_is(self):
        self.mark()
        h = self.helper()
        self.assertEqual(h.on(), "locked")
        self.assertEqual(self.run.calls, [], "not a single command")
        self.assertFalse(self.exists(self.paths.sshd_conf) or self.exists(self.paths.sudoers))
        st = h.status()
        self.assertEqual((st["on"], st["locked"]), (True, "setup.sh"))

    def test_so_is_one_whose_user_can_sudo(self):
        self.groups.append(self.me)
        self.assertEqual(self.helper().on(), "locked")
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.helper().status()["locked"], "sudo group")


class Extras(HelperBase):
    def test_only_whats_missing_and_its_written_down(self):
        self.run.dpkg.add("evtest")  # the image has it already
        os.makedirs(os.path.dirname(self.paths.rules["uinput"]))
        with open(self.paths.rules["uinput"], "w") as f:
            f.write("# the image's\n")
        self.helper().on()
        self.assertEqual(self.helper().extras(), "installed")
        install = self.run.ran("apt-get", "install")
        self.assertEqual(install, [["apt-get", "install", "-y", "-qq", "--no-install-recommends", "iperf3",
                                    "python3-venv"]])
        self.assertLess(self.run.calls.index(["apt-get", "update", "-qq"]), self.run.calls.index(install[0]),
                        "an image's apt lists are gone")
        x = self.state()["extras"]
        self.assertEqual((x["state"], x["packages"], x["rules"]), ("installed", ["iperf3", "libiperf0", "python3-venv"],
                                                                   ["uhid"]))
        with open(self.paths.rules["uhid"]) as f:
            self.assertIn('KERNEL=="uhid", GROUP="input", MODE="0660"', f.read())
        with open(self.paths.rules["uinput"]) as f:
            self.assertEqual(f.read(), "# the image's\n", "the image's own rule is left alone")
        venv = [c for c in self.run.calls if "venv" in c]
        self.assertEqual(venv[0][:4], ["python3", "-m", "venv", "--system-site-packages"])
        self.assertTrue(x["venv"])
        self.assertTrue(x["dry_run"])
        self.assertTrue(self.exists(os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")))
        pip = [c for c in self.run.calls if c[0].endswith("/bin/pip")]
        self.assertEqual(pip[0][1:], ["install", "-q", "hid-tools==0.12", "pyudev"])

    def test_a_failure_is_said_and_the_rest_still_goes(self):
        self.helper().on()
        self.run.replies[("apt-get", "update")] = (100, "", "E: Could not resolve deb.debian.org")
        h = self.helper()
        self.assertEqual(h.extras(), "failed")
        x = self.state()["extras"]
        self.assertIn("Could not resolve", x["error"])
        self.assertEqual(x["rules"], ["uhid", "uinput"])
        self.assertNotIn("pending", x)
        self.assertEqual(len(self.run.ran("apt-get", "update")), 4, "a network still coming up is waited for")
        self.assertEqual(self.slept, list(devhelper.APT_RETRY_S))

    def test_the_network_coming_up_late(self):
        self.helper().on()
        calls = []
        real = self.run.__call__

        def run(args, **kw):
            if args[:2] == ["apt-get", "update"]:
                calls.append(1)
                if len(calls) < 3:
                    return subprocess.CompletedProcess(args, 100, "", "E: Temporary failure resolving")
            return real(args, **kw)
        h = self.helper()
        h.run = run
        self.assertEqual(h.extras(), "installed")
        self.assertEqual((len(calls), self.slept), (3, [10, 20]))

    def test_a_dry_run_already_there_stays(self):
        dry = os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")
        os.makedirs(os.path.dirname(dry))
        open(dry, "w").close()
        self.helper().on()
        self.helper().extras()
        self.assertFalse(self.state()["extras"]["dry_run"])
        self.helper().off()
        self.assertTrue(self.exists(dry), "not developer mode's to take away")

    def test_not_while_off(self):
        self.assertEqual(self.helper().extras(), "not on")
        self.assertEqual(self.run.calls, [])


class Off(HelperBase):
    def on_with_everything(self):
        self.helper().on()
        self.helper().extras()
        devhelper.add_key(self.keys(), parse_key(ED))
        os.makedirs(os.path.join(self.home, "couchmix", "venv", "bin"))
        self.run.calls.clear()

    def test_off_takes_it_all_away(self):
        self.on_with_everything()
        self.run.dpkg.add("vim")  # the console's own
        h = self.helper()
        venv = os.path.join(self.home, "couchmix", "venv")
        self.assertEqual(h.off(), "off")
        for p in (self.keys(), self.paths.sudoers, self.paths.sshd_conf, self.paths.rules["uhid"],
                  self.paths.rules["uinput"], venv, os.path.join(self.home, ".config", "couchmix", "reboot-dry-run")):
            self.assertFalse(self.exists(p), p)
        self.assertIn(["systemctl", "disable", "--now", "ssh.service"], self.run.calls)
        self.assertIn(["pkill", "-x", "sshd-session"], self.run.calls)
        self.assertEqual(self.run.calls[0], ["systemctl", "stop", "couchmix-devmode@extras.service"],
                         "an install still going is stopped first")
        purge = self.run.ran("apt-get", "purge")
        self.assertEqual(purge, [["apt-get", "purge", "-y", "-qq", "evtest", "iperf3", "libiperf0", "python3-venv"]])
        self.assertIn("vim", self.run.dpkg)
        s = self.state()
        self.assertEqual((s["on"], s["extras"]), (False, {"state": "none"}))

    def test_an_install_stopped_part_way_is_taken_away_too(self):
        self.helper().on()
        s = self.state()
        s["extras"].update(state="installing", pending=["iperf3", "evtest"])
        self.helper().save(s)
        self.run.dpkg.add("iperf3")  # it got that far
        self.helper().off()
        self.assertEqual(self.run.ran("apt-get", "purge"), [["apt-get", "purge", "-y", "-qq", "iperf3"]])
        self.assertIn(["dpkg", "--configure", "-a"], self.run.calls)

    def test_a_setup_sh_console_refuses_and_nothing_happens(self):
        self.on_with_everything()
        self.mark()
        with self.assertRaises(Refused) as e:
            self.helper().off()
        self.assertIn("stays on", str(e.exception))
        self.assertEqual(self.run.calls, [], "not even the extras' unit stopped")
        for p in (self.keys(), self.paths.sudoers, self.paths.sshd_conf):
            self.assertTrue(self.exists(p), p)

    def test_and_one_whose_user_can_sudo(self):
        self.groups.append(self.me)
        devhelper.add_key(self.keys(), parse_key(ED))
        with self.assertRaises(Refused):
            self.helper().off()
        self.assertEqual(self.run.calls, [])
        self.assertTrue(self.exists(self.keys()))

    def test_main_takes_its_verbs_only(self):
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(devhelper.main(["sideways"]), 2)
        self.assertIn("usage", err.getvalue())


class Boot(HelperBase):
    def put(self, text):
        os.makedirs(os.path.dirname(self.paths.boot_key), exist_ok=True)
        with open(self.paths.boot_key, "w") as f:
            f.write(text)

    def test_the_key_goes_in_and_developer_mode_goes_on(self):
        self.put("# my Mac\n\n" + ECDSA + "\n" + ED + "\n")
        self.assertEqual(self.helper().boot(), "on")
        with open(self.keys()) as f:
            self.assertEqual(f.read(), ECDSA + "\n", "the first key only")
        self.assertFalse(self.exists(self.paths.boot_key))
        self.assertTrue(self.exists(self.paths.boot_key + ".used"))
        self.assertEqual(self.state()["how"], "boot")
        self.assertIn(["systemctl", "reload-or-restart", "--no-block", "ssh.service"], self.run.calls,
                      "not waited for, from inside the boot")

    def test_a_file_with_no_key(self):
        self.put('command="x" ' + ED + "\nnot a key\n")
        with self.assertRaises(Failed):
            self.helper().boot()
        self.assertTrue(self.exists(self.paths.boot_key + ".bad"))
        self.assertFalse(self.exists(self.keys()))
        self.assertFalse(self.exists(self.paths.sudoers))

    def test_on_a_setup_sh_console_only_the_key(self):
        self.mark()
        self.put(ED + "\n")
        self.assertEqual(self.helper().boot(), "locked")
        self.assertTrue(self.exists(self.keys()))
        self.assertFalse(self.exists(self.paths.sudoers) or self.exists(self.paths.sshd_conf))
        self.assertEqual(self.run.calls, [])
        self.assertTrue(self.exists(self.paths.boot_key + ".used"))

    def test_on_failing_still_renames_it(self):
        self.put(ED + "\n")
        self.run.replies[("sshd", "-t")] = (255, "", "bad")
        with self.assertRaises(Failed):
            self.helper().boot()
        self.assertTrue(self.exists(self.paths.boot_key + ".used"), "never again at every boot")


class Install(unittest.TestCase):
    """install.sh as far as it goes without root: it refuses what isn't a
    user name before anything else."""

    def test_a_user_name_only(self):
        script = os.path.join(os.path.dirname(HERE), "devmode", "install.sh")
        for bad in ("root;rm", "Bob", "../x", ""):
            r = subprocess.run(["sh", script, bad], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, bad)

    def test_the_polkit_rule_allows_two_units_and_one_verb(self):
        with open(os.path.join(os.path.dirname(HERE), "devmode", "50-couchmix-devmode.rules.in")) as f:
            rule = f.read()
        self.assertIn('subject.user == "@USER@"', rule)
        self.assertIn('action.lookup("verb") == "start"', rule)
        self.assertEqual(sorted(set(__import__("re").findall(r'"(couchmix-devmode@\w+\.service)"', rule))),
                         ["couchmix-devmode@off.service", "couchmix-devmode@on.service"])


if __name__ == "__main__":
    unittest.main()
