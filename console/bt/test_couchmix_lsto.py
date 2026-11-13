#!/usr/bin/env python3
"""couchmix_lsto.c, the helper that sets a pad's link supervision timeout
(milestone 015): built, then asked what it can answer without an adapter,
then run against a fake controller (an LD_PRELOAD shim standing in for the
kernel's raw HCI socket) for what it sends, what it makes of the answers,
and which capabilities it holds when. The real write needs a Bluetooth
adapter, a connected pad and CAP_NET_RAW: that's checked on the Pi
(MILESTONE_015.md). Needs a C compiler and Linux; in the sim (from console/),
as the sim's user and as root (the capability tests need root):

  docker run --rm -v "$PWD":/console -w /console couchmix-sim python3 bt/test_couchmix_lsto.py
  docker run --rm -u 0 -v "$PWD":/console -w /console couchmix-sim python3 bt/test_couchmix_lsto.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CC = shutil.which("cc") or shutil.which("gcc")
# setup.sh's lsto step, which the SD card image runs too.
SETUP = os.path.join(HERE, "..", "pi", "steps", "devices.sh")
CAP_NET_RAW = 1 << 13
ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
# The fake controller's writes need CAP_NET_RAW, as the kernel's do: root's.
needs_root = unittest.skipUnless(ROOT, "writing needs CAP_NET_RAW: run as root")

# The kernel's side of a raw HCI socket, for the helper: socket() gives one
# end of a SOCK_SEQPACKET pair (an HCI socket keeps packets whole too),
# HCIGETCONNINFO answers from FAKE_HCI_CONN ("handle,role", c or p; unset:
# no link), and each write() is logged with the capabilities in force, then
# answered with the next of FAKE_HCI_SCRIPT's ";"-separated lists of
# ","-separated hex events. Write Link Supervision Timeout without
# CAP_NET_RAW effective is EPERM, as the kernel's security filter has it.
SHIM = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <linux/capability.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

static int fake = -1, peer = -1, writes = 0;

static void caps(uint32_t *eff, uint32_t *prm) {
    struct __user_cap_header_struct h = {_LINUX_CAPABILITY_VERSION_3, 0};
    struct __user_cap_data_struct d[2];
    memset(d, 0, sizeof d);
    syscall(SYS_capget, &h, d);
    *eff = d[0].effective;
    *prm = d[0].permitted;
}

static void note(const char *what, const unsigned char *b, size_t n) {
    const char *path = getenv("FAKE_HCI_LOG");
    FILE *f = path ? fopen(path, "a") : NULL;
    if (!f)
        return;
    uint32_t eff, prm;
    caps(&eff, &prm);
    fprintf(f, "%s eff=%x prm=%x ", what, eff, prm);
    for (size_t i = 0; i < n; i++)
        fprintf(f, "%02x", b[i]);
    fprintf(f, "\n");
    fclose(f);
}

int socket(int domain, int type, int protocol) {
    static int (*real)(int, int, int);
    if (!real)
        real = dlsym(RTLD_NEXT, "socket");
    if (domain != 31)
        return real(domain, type, protocol);
    int sv[2];
    if (socketpair(AF_UNIX, SOCK_SEQPACKET, 0, sv) < 0)
        return -1;
    fake = sv[0];
    peer = sv[1];
    note("socket", NULL, 0);
    return fake;
}

int bind(int fd, const struct sockaddr *a, socklen_t n) {
    static int (*real)(int, const struct sockaddr *, socklen_t);
    if (!real)
        real = dlsym(RTLD_NEXT, "bind");
    if (fd == fake) {
        const unsigned short *sa = (const unsigned short *)a;
        char what[32];
        snprintf(what, sizeof what, "bind dev=%u chan=%u", sa[1], sa[2]);
        note(what, NULL, 0);
        return 0;
    }
    return real(fd, a, n);
}

int setsockopt(int fd, int level, int name, const void *v, socklen_t n) {
    static int (*real)(int, int, int, const void *, socklen_t);
    if (!real)
        real = dlsym(RTLD_NEXT, "setsockopt");
    return fd == fake ? 0 : real(fd, level, name, v, n);
}

int ioctl(int fd, unsigned long req, ...) {
    static int (*real)(int, unsigned long, ...);
    if (!real)
        real = dlsym(RTLD_NEXT, "ioctl");
    va_list ap;
    va_start(ap, req);
    unsigned char *arg = va_arg(ap, unsigned char *);
    va_end(ap);
    if (fd != fake)
        return real(fd, req, arg);
    note("conninfo", arg, 7);
    const char *conn = getenv("FAKE_HCI_CONN");
    if (!conn) {
        errno = ENOENT;
        return -1;
    }
    unsigned handle = (unsigned)strtoul(conn, NULL, 0);
    const char *comma = strchr(conn, ',');
    uint32_t mode = comma && comma[1] == 'c' ? 1 : 0;
    unsigned char *ci = arg + 8;  /* after the request: bdaddr, type, padding */
    ci[0] = handle & 0xff;
    ci[1] = handle >> 8;
    memcpy(ci + 2, arg, 6);
    memcpy(ci + 12, &mode, 4);
    return 0;
}

ssize_t write(int fd, const void *buf, size_t n) {
    static ssize_t (*real)(int, const void *, size_t);
    if (!real)
        real = dlsym(RTLD_NEXT, "write");
    if (fd != fake)
        return real(fd, buf, n);
    const unsigned char *b = buf;
    note("cmd", b, n);
    uint32_t eff, prm;
    caps(&eff, &prm);
    if (n >= 3 && b[1] == 0x37 && b[2] == 0x0c && !(eff & (1u << 13))) {
        errno = EPERM;
        return -1;
    }
    const char *script = getenv("FAKE_HCI_SCRIPT");
    for (int i = 0; script && i < writes; i++)
        script = (script = strchr(script, ';')) ? script + 1 : NULL;
    writes++;
    while (script && *script && *script != ';') {
        unsigned char ev[400];
        size_t len = 0;
        while (script[0] && script[0] != ',' && script[0] != ';' && len < sizeof ev) {
            unsigned v;
            sscanf(script, "%2x", &v);
            ev[len++] = (unsigned char)v;
            script += 2;
        }
        real(peer, ev, len);
        if (*script == ',')
            script++;
    }
    if (getenv("FAKE_HCI_HUP")) {
        close(peer);
        peer = -1;
    }
    return (ssize_t)n;
}

ssize_t read(int fd, void *buf, size_t n) {
    static ssize_t (*real)(int, void *, size_t);
    static int eintr_done = 0;
    if (!real)
        real = dlsym(RTLD_NEXT, "read");
    if (fd == fake) {
        if (getenv("FAKE_HCI_EINTR_ONCE") && !eintr_done) {
            eintr_done = 1;
            errno = EINTR;
            return -1;
        }
        const char *err = getenv("FAKE_HCI_READ_ERR");
        if (err && *err) {
            errno = atoi(err);
            return -1;
        }
    }
    return real(fd, buf, n);
}
"""

# A small program that prints its own capabilities, for setup.sh's xattr.
CAPPROBE = r"""
#include <linux/capability.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>
int main(void) {
    struct __user_cap_header_struct h = {_LINUX_CAPABILITY_VERSION_3, 0};
    struct __user_cap_data_struct d[2];
    memset(d, 0, sizeof d);
    syscall(SYS_capget, &h, d);
    printf("%x %x %d\n", d[0].permitted, d[0].effective, (int)getuid());
    return 0;
}
"""

ADDR = "E4:17:D8:C5:97:08"


def complete(opcode, *ret):
    """A Command Complete event: one command allowed, the opcode, then the
    return parameters (status first), as hex."""
    params = bytes([1, opcode & 0xFF, opcode >> 8, *ret])
    return (bytes([0x04, 0x0E, len(params)]) + params).hex()


def lsto(opcode, status, handle, slots=None):
    ret = [status, handle & 0xFF, handle >> 8]
    if slots is not None:
        ret += [slots & 0xFF, slots >> 8]
    return complete(opcode, *ret)


READ, WRITE = 0x0C36, 0x0C37


@unittest.skipUnless(CC and sys.platform.startswith("linux"), "needs a C compiler on Linux")
class Helper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="lsto-")
        os.chmod(cls.tmp, 0o755)
        cls.bin = os.path.join(cls.tmp, "couchmix-lsto")
        cls.build([os.path.join(HERE, "couchmix_lsto.c")], cls.bin)
        cls.shim = os.path.join(cls.tmp, "libfakehci.so")
        cls.build_source(SHIM, cls.shim, "-shared", "-fPIC", "-ldl")

    @classmethod
    def build(cls, sources, out, *flags):
        r = subprocess.run([CC, "-O2", "-Wall", "-Wextra", "-Werror", "-o", out, *sources, *flags],
                           capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(r.stderr)

    @classmethod
    def build_source(cls, source, out, *flags):
        src = out + ".c"
        with open(src, "w") as f:
            f.write(source)
        r = subprocess.run([CC, "-O2", "-Wall", "-o", out, src, *flags], capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(r.stderr)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_it(self, *args, env=None):
        r = subprocess.run([self.bin, *args], capture_output=True, text=True, env=env, timeout=10)
        self.assertLessEqual(len(r.stdout.splitlines()), 1, r.stdout)
        return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None)

    def fake(self, *args, conn="12,c", script=(), extra_env=None):
        """The helper against the fake controller: (exit code, its JSON,
        [(what, effective caps, permitted caps, hex)] the shim saw)."""
        log = os.path.join(self.tmp, "hci.log")
        if os.path.exists(log):
            os.unlink(log)
        env = {"LD_PRELOAD": self.shim, "FAKE_HCI_LOG": log, "FAKE_HCI_SCRIPT": ";".join(script)}
        if conn:
            env["FAKE_HCI_CONN"] = conn
        if extra_env:
            env.update(extra_env)
        code, out = self.run_it(*args, env=env)
        seen = []
        if os.path.exists(log):
            with open(log) as f:
                for line in f:
                    m = re.match(r"(.+?) eff=(\w+) prm=(\w+) (\w*)$", line.rstrip("\n"))
                    seen.append((m[1], int(m[2], 16), int(m[3], 16), m[4]))
        return code, out, seen

    def cmds(self, seen):
        return [hexed for what, _, _, hexed in seen if what == "cmd"]

    # ── its arguments ──
    def test_usage(self):
        for args in ((), ("-i", "hci0"), ("a", "b", "c")):
            self.assertEqual(self.run_it(*args), (2, None), args)

    def test_what_it_refuses_before_it_looks(self):
        for args, error in ((("E4:17:D8:C5:97:0",), "bad_address"), (("E4:17:D8:C5:97:0G",), "bad_address"),
                            (("E4:17:D8:C5:97:08x",), "bad_address"), ((ADDR, "0"), "bad_slots"),
                            ((ADDR, "65536"), "bad_slots"),
                            ((ADDR, "80x"), "bad_slots"),
                            (("-i", "wlan0", ADDR), "bad_adapter")):
            code, out = self.run_it(*args)
            self.assertEqual((code, out["ok"], out["error"]), (1, False, error), args)

    def test_only_exactly_an_address(self):
        """sscanf's %x would have taken spaces, newlines, signs and 0x: none
        is an address, and a newline would have split its line of JSON."""
        for bad in (" 1: 2: 3: 4: 5: 6", "\n1:\n2:\n3:\n4:\n5:\n6", "+1:+2:+3:+4:+5:+6", "-1:-2:-3:-4:-5:-6",
                    "E4:17:D8:C5:97:08\n", "E4-17-D8-C5-97-08", "E4:17:D8:C5:97::8", "0xE:17:D8:C5:97:08",
                    "E4:17:D8:C5:97:0\"", "E4:17:D8:C5:97:0\\"):
            code, out, seen = self.fake(bad, "8000")
            self.assertEqual((code, out["error"], out["address"]), (1, "bad_address", "?"), repr(bad))
            self.assertEqual(seen, [], "nothing opened")

    def test_only_an_adapter_by_its_name(self):
        for bad in ("hci", "hci-1", "hci+1", "hci 1", "hci01", "hci10000", "hci99999999999", "hci0\n", "HCI0",
                    "hci0x", "xhci0"):
            code, out, seen = self.fake("-i", bad, ADDR, "8000")
            self.assertEqual((code, out["error"], out["adapter"]), (1, "bad_adapter", "hci0"), repr(bad))
            self.assertEqual(seen, [])
        code, out, seen = self.fake("-i", "hci9999", ADDR, script=[lsto(READ, 0, 12, 32000)])
        self.assertEqual((code, out["adapter"]), (0, "hci9999"))
        self.assertEqual(seen[1][0], "bind dev=9999 chan=0")

    @needs_root
    def test_only_slots_in_its_range(self):
        """1 s to 40.9 s: digits only. Under a second every stall would
        drop a pad."""
        for bad in ("1", "1599", "+8000", " 8000", "8000 ", "08000", "-8000", "0x1f40", "65536", "4294975296",
                    "8e3", ""):
            code, out, seen = self.fake(ADDR, bad)
            self.assertEqual((code, out["error"]), (1, "bad_slots"), repr(bad))
            self.assertEqual(seen, [])
        for good in ("1600", "65535"):
            code, out, _ = self.fake(ADDR, good, script=[lsto(READ, 0, 12, 32000), lsto(WRITE, 0, 12),
                                                        lsto(READ, 0, 12, int(good))])
            self.assertEqual((code, out["slots"]), (0, int(good)))

    def test_its_answer_is_always_json(self):
        """Whatever was typed: here, with no adapter (or no Bluetooth in
        the kernel), it says so, in one line of JSON."""
        code, out = self.run_it("-i", "hci7", ADDR.lower(), "8000")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn(out["error"], ("no_bluetooth", "no_adapter", "not_connected"))
        self.assertEqual((out["address"], out["adapter"]), (ADDR, "hci7"))
        code, out = self.run_it('E4:17:D8:C5:97:0"')
        self.assertEqual((out["error"], out["address"]), ("bad_address", "?"))

    def test_check_needs_an_adapter_too(self):
        """--check writes to a link that isn't there, to see that it may:
        here there's no adapter to ask."""
        code, out = self.run_it("-i", "hci7", "--check")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn(out["error"], ("no_bluetooth", "no_adapter"))
        code, out = self.run_it("--check", "8000")
        self.assertEqual((code, out["error"]), (1, "bad_address"), "--check takes nothing more")

    # ── against the fake controller ──
    def test_no_link_no_command(self):
        code, out, seen = self.fake(ADDR, "8000", conn=None)
        self.assertEqual((code, out["error"]), (1, "not_connected"))
        self.assertEqual(self.cmds(seen), [], "nothing is sent for a link that isn't there")
        conninfo = next(h for what, _, _, h in seen if what == "conninfo")
        self.assertEqual(conninfo, "0897c5d817e4" + "01", "the address little-endian, an ACL link")

    def test_reading_only(self):
        code, out, seen = self.fake(ADDR, script=[lsto(READ, 0, 12, 32000)])
        self.assertEqual(out, {"ok": True, "address": ADDR, "adapter": "hci0", "handle": 12, "role": "central",
                               "was": 32000, "slots": 32000, "ms": 20000.0})
        self.assertEqual(self.cmds(seen), ["01360c020c00"])

    @needs_root
    def test_writing(self):
        code, out, seen = self.fake("-i", "hci1", ADDR, "8000",
                                    script=[lsto(READ, 0, 12, 32000), lsto(WRITE, 0, 12), lsto(READ, 0, 12, 8000)])
        self.assertEqual((code, out["was"], out["slots"], out["ms"], out["adapter"]), (0, 32000, 8000, 5000.0, "hci1"))
        self.assertEqual(self.cmds(seen), ["01360c020c00", "01370c040c00401f", "01360c020c00"],
                         "read, write that handle, read back: nothing else")

    @needs_root
    def test_a_peripheral_link(self):
        code, out, _ = self.fake(ADDR, "8000", conn="12,p",
                                 script=[lsto(READ, 0, 12, 32000), lsto(WRITE, 0x0C, 12)])
        self.assertEqual((code, out["error"]), (1, "not_central"))
        code, out, _ = self.fake(ADDR, "8000", script=[lsto(READ, 0, 12, 32000), lsto(WRITE, 0x0C, 12)])
        self.assertEqual((code, out["error"]), (1, "disallowed"))
        code, out, _ = self.fake(ADDR, "8000", script=[lsto(READ, 0, 12, 32000), lsto(WRITE, 0x12, 12)])
        self.assertEqual((code, out["error"], out["detail"]), (1, "refused", "status 0x12"))
        status = (bytes([0x04, 0x0F, 4, 0x01, 1, 0x37, 0x0C])).hex()  # Command Status: Unknown Command
        code, out, _ = self.fake(ADDR, "8000", script=[lsto(READ, 0, 12, 32000), status])
        self.assertEqual((code, out["error"], out["detail"]), (1, "refused", "status 0x01"))

    def test_answers_that_arent_its_own(self):
        """A raw socket hears every answer: others' commands, malformed
        ones, a success for another link's handle. It waits for its own."""
        noise = [
            "04",  # too short
            "040e",  # too short
            "02" + "0e0401360c00",  # not an event
            "040e0901360c000c00",  # its length says 9, 6 came
            "040e0401360c",  # its length says 4, 3 came
            complete(0x0C35, 0, 12, 0, 0x40, 0x1F),  # another command
            "04ff03000000",  # another event
            lsto(READ, 0, 13, 1234),  # another handle
            "040e" + "ff" + "01360c00" + "00" * 251,  # longer than its buffer
            "040e" + "ff" + "01360c00" + "00" * 300,
        ]
        code, out, _ = self.fake(ADDR, script=[",".join(noise + [lsto(READ, 0, 12, 32000)])])
        self.assertEqual((code, out["was"]), (0, 32000))

    @needs_root
    def test_no_answer(self):
        code, out, _ = self.fake(ADDR, "8000", script=[lsto(READ, 0, 12, 32000)])
        self.assertEqual((code, out["error"]), (1, "timeout"))
        code, out, _ = self.fake(ADDR, script=[lsto(READ, 0, 12)])  # status and handle, no value
        self.assertEqual((code, out["error"]), (1, "read_failed"), "a short answer isn't one")

    def test_a_failed_read(self):
        code, out, seen = self.fake(ADDR, "8000", script=[lsto(READ, 0x02, 12)])
        self.assertEqual((code, out["error"]), (1, "read_failed"))
        self.assertEqual(len(self.cmds(seen)), 1, "no write after it")

    def test_adapter_disconnect_fails_at_once_without_spinning(self):
        """POLLHUP/EOF or a fatal read() error (ENODEV) fails immediately
        instead of busy-spinning until the 2 s deadline; EINTR retries."""
        import errno as errno_mod
        import time

        t0 = time.monotonic()
        code, out, _ = self.fake(ADDR, extra_env={"FAKE_HCI_HUP": "1"})
        took_hup = time.monotonic() - t0
        self.assertEqual((code, out["error"]), (1, "read_failed"))
        self.assertLess(took_hup, 0.5, f"POLLHUP/EOF spun for {took_hup:.2f} s")

        t0 = time.monotonic()
        code, out, _ = self.fake(ADDR, script=["04"], extra_env={"FAKE_HCI_READ_ERR": str(errno_mod.ENODEV)})
        took_err = time.monotonic() - t0
        self.assertEqual((code, out["error"]), (1, "read_failed"))
        self.assertLess(took_err, 0.5, f"ENODEV read spun for {took_err:.2f} s")

        code, out, _ = self.fake(ADDR, script=[lsto(READ, 0, 12, 32000)], extra_env={"FAKE_HCI_EINTR_ONCE": "1"})
        self.assertEqual((code, out["ok"], out["was"]), (0, True, 32000))

    def test_without_the_capability(self):
        """Not permitted, it says so, and the read alone still works."""
        if ROOT:
            self.skipTest("root has it")
        code, out, seen = self.fake(ADDR, "8000", script=[lsto(READ, 0, 12, 32000)])
        self.assertEqual((code, out["error"]), (1, "not_permitted"))
        code, out, seen = self.fake("--check")
        self.assertEqual((code, out["error"]), (1, "not_permitted"))

    @needs_root
    def test_check(self):
        code, out, seen = self.fake("--check", script=[lsto(WRITE, 0x12, 0x0EFF)])
        self.assertEqual((code, out["ok"]), (0, True))
        self.assertIn("0x12", out["check"])
        self.assertEqual(self.cmds(seen), ["01370c04ff0e401f"])

    # ── the capability ──
    @needs_root
    def test_the_capability_only_for_its_write(self):
        """Run as root: from the start nothing effective and only
        CAP_NET_RAW permitted; effective for the write alone; then nothing,
        for the read back and everything after."""
        code, out, seen = self.fake(ADDR, "8000", script=[lsto(READ, 0, 12, 32000), lsto(WRITE, 0, 12),
                                                         lsto(READ, 0, 12, 8000)])
        self.assertEqual(code, 0, out)
        caps = [(what if what != "cmd" else h[:8], eff, prm) for what, eff, prm, h in seen]
        self.assertEqual(caps, [("socket", 0, CAP_NET_RAW), ("bind dev=0 chan=0", 0, CAP_NET_RAW),
                                ("conninfo", 0, CAP_NET_RAW), ("01360c02", 0, CAP_NET_RAW),
                                ("01370c04", CAP_NET_RAW, CAP_NET_RAW), ("01360c02", 0, 0)])
        code, out, seen = self.fake("--check", script=[lsto(WRITE, 0x12, 0x0EFF)])
        self.assertEqual([(eff, prm) for what, eff, prm, _ in seen if what == "cmd"], [(CAP_NET_RAW, CAP_NET_RAW)])

    @unittest.skipUnless(ROOT and shutil.which("setpriv"),
                         "needs root and setpriv")
    def test_setup_sh_gives_it_cap_net_raw(self):
        """The bytes setup.sh writes as security.capability (it has no
        setcap): a program with them, run by another user, has CAP_NET_RAW
        permitted and effective, and nothing else. The helper with them
        starts (its capset works) and drops the effective set."""
        with open(SETUP) as f:
            text = f.read()
        snippet = re.search(r"sudo python3 -c '(import os, struct, sys; os.setxattr[^']*)' \"\$lsto\"", text)
        self.assertTrue(snippet, "step_lsto's setxattr line")
        probe = os.path.join(self.tmp, "capprobe")
        self.build_source(CAPPROBE, probe)
        capped = os.path.join(self.tmp, "couchmix-lsto-capped")
        shutil.copy(self.bin, capped)
        for path in (probe, capped):
            os.chmod(path, 0o755)
            subprocess.run([sys.executable, "-c", snippet[1], path], check=True)
        as_user = ["setpriv", "--reuid=1000", "--regid=1000", "--clear-groups", "--inh-caps=-all"]
        r = subprocess.run(as_user + [probe], capture_output=True, text=True, check=True)
        self.assertEqual(r.stdout.split(), [f"{CAP_NET_RAW:x}", f"{CAP_NET_RAW:x}", "1000"])
        r = subprocess.run(as_user + [capped, "-i", "hci7", ADDR, "8000"], capture_output=True, text=True)
        out = json.loads(r.stdout)
        self.assertIn(out["error"], ("no_bluetooth", "no_adapter", "not_connected"), "not caps_failed")


if __name__ == "__main__":
    unittest.main()
