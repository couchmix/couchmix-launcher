"""Developer mode, as couchmix-system runs it (milestone 020).

Every console runs the same image: no SSH, and the console's user can't
sudo. Developer mode turns that on and off. What needs root is
devhelper.py's, run as couchmix-devmode@on.service and @off.service, which
polkit lets this user start (devmode/install.sh); this side keeps the
state the launcher shows, starts those units, and enrolls a key.

Enrolling: while the launcher's Developer mode screen shows a 6-digit
code, this listens on TCP port PORT, advertised over mDNS as a
_couchmix-dev._tcp service (mdns.py, while it lasts), for one line
of JSON: {"code": "123456", "key": "ssh-ed25519 AAAA... me@mac"}. The
right code with a public key (ed25519, ECDSA or RSA, checked by
devhelper.parse_key) doesn't add it yet: the TV shows the key's
fingerprint (enroll.pending) and the connection gets {"ok": true,
"pending": true, "fingerprint"}, and only someone with the controller,
choosing Add key once it matches what couchmix-dev printed, adds it to
this user's ~/.ssh/authorized_keys ({"cmd": "devmode_enroll", "accept":
true}; written as parsed, never as sent). The code alone isn't enough: the
network can't be trusted with it (anyone on it can answer couchmix-dev's
mDNS question, take the code and the key, and send the code with a key of
their own), and 10^6 codes are too few to bind a key to. Either way that's
the end of the code: the connection gets {"ok": true, "user", "host",
"fingerprint", "added"} or {"ok": false, "error": "declined"}. Nothing
else is taken. A code lasts CODE_S, and the TV waits CONFIRM_S for its
answer; a wrong one costs a try, and after CODE_TRIES a new code comes up
on the screen; after CODES_MAX of those it stops ("too_many"). Tries come
at most one a second, from anyone (shared, so more addresses don't buy
more guesses; anyone on the network can use them up, and Add a key on the
TV starts again), a connection has CONN_S to say its line, and CONNS_MAX
are open at once; only from this network (nearby: a private (RFC 1918),
unique local, link-local or loopback address, or one on a network the
console is on). The other replies: {"ok": false, "error": "wrong_code"
(with tries_left) | "bad_key" (with detail) | "bad_request" | "slow_down"
| "busy" | "not_nearby"}. The code is never logged.

Who can turn it on: someone with the controller, in front of the TV, and
anything running as the console's user, which polkit lets start the
helper (the launcher is such a thing). The code keeps the network out;
it can't keep out code already running as that user.

A console set up by console/pi/setup.sh (the dev Pi), or whose user is in
the sudo group, has developer mode on for good ("locked"): off is refused
here and in the helper, and enrolling only adds a key.

In the state ("devmode"):
  {"available": bool (the helper is installed), "on": bool, "locked": null |
   "setup.sh" | "sudo group", "busy": null | "on" | "off", "how": null | "ui" |
   "boot", "ssh": "active" | "inactive" | ... | null, "keys": n, "user", "host",
   "extras": "none" | "installing" | "installed" | "failed", "extras_error",
   "error": null | why the last on or off didn't work,
   "enroll": null | {"code": "123456" | null (once it's over), "for_s", "tries_left",
                     "port", "advertised": bool, "ended": null | "enrolled" |
                     "expired" | "too_many" | "error", "error", "key": null |
                     {"fingerprint", "comment"}}}
"""

import errno
import hmac
import ipaddress
import json
import os
import pwd
import secrets
import selectors
import socket
import subprocess
import sys
import threading
import time

from . import devhelper

PORT = 7979
SERVICE_TYPE = "_couchmix-dev._tcp"
CODE_S = 300.0  # a code works this long
CODE_TRIES = 3  # wrong codes before a new one
CODES_MAX = 4  # codes spent on wrong tries before enrolling stops
CONN_S = 10.0  # a connection's time to send its line
CONNS_MAX = 4
TRY_GAP_S = 1.0  # one try a second, from anyone
CONFIRM_S = 120.0  # the TV's wait for Add key or Don't add
LINE_MAX = devhelper.KEY_LINE_MAX + 512
POLL_S = 2.0  # the state read again this often while something's under way
JOB_S = 600.0  # systemctl start's wait for the helper (on, and off with its purge; the extras go on after on)
HELPER = "/usr/local/libexec/couchmix-devmode"
UNIT = "couchmix-devmode@{}.service"
# What advertises the listener: avahi-publish's arguments follow it.
PUBLISH = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "mdns.py")]


class Locked(Exception):
    """Developer mode stays on here."""


def new_code():
    return f"{secrets.randbelow(1_000_000):06d}"


def local_networks(if_inet6="/proc/net/if_inet6", run=subprocess.run):
    """The networks this console is on: its interfaces' IPv6 prefixes and
    IPv4 subnets (a home network can hand out global addresses)."""
    nets = []
    try:
        with open(if_inet6) as f:
            for line in f:
                p = line.split()
                if len(p) >= 3 and int(p[2], 16) < 128:
                    a = ":".join(p[0][i:i + 4] for i in range(0, 32, 4))
                    nets.append(ipaddress.ip_network(f"{a}/{int(p[2], 16)}", strict=False))
    except (OSError, ValueError):
        pass
    try:
        out = run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        for word in (out or "").split():
            if "/" in word and word.count(".") == 3:
                nets.append(ipaddress.ip_network(word, strict=False))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return nets


# A home network's own addresses, named rather than ipaddress's is_private:
# that also takes Teredo (2001::/32) and 6to4 (2002::/16), which are on the
# internet, and the documentation and benchmarking ranges.
HOME_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # RFC 1918
    "169.254.0.0/16", "127.0.0.0/8",  # link-local, loopback
    "fc00::/7", "fe80::/10", "::1/128"))  # unique local, link-local, loopback


def nearby(addr, networks=()):
    """A computer on this network: a private (RFC 1918), unique local,
    link-local or loopback address (IPv4 inside IPv6 too), or one on a
    network this console is on. A router forwarding the port from the
    internet doesn't make one."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in (*HOME_NETS, *networks))


class Enroller:
    """The code, its listener and its mDNS record, while it lasts. Lives
    on the service's loop: sel is its selector, after(s, fn) its timers.
    on_key(key) adds a key, and says if it did; changed() is news."""

    def __init__(self, sel, after, on_key, changed, log, user, host, port=PORT, publish=None,
                 clock=time.monotonic, bind=""):
        self.sel, self.after, self.on_key, self.changed, self.log = sel, after, on_key, changed, log
        self.user, self.host, self.clock, self.bind = user, host, clock, bind
        self.want_port = self.port = port  # 0: any (tests), and port is the one it got
        self.publish = list(publish or PUBLISH)
        self.code = None
        self.n = 0  # one more for each code
        self.until = None
        self.tries = CODE_TRIES
        self.spent = 0  # codes spent on wrong tries
        self.listener = None
        self.conns = {}  # socket -> {"buf", "peer", "n"}
        self.conn_n = 0
        self.last_try = None
        self.mdns = None
        self.ended = None
        self.error = None
        self.key = None
        self.pending = None  # a key with the right code, on the TV: {"sock", "key", "peer", "n"}
        self.networks = []  # the console's own, read as a code comes up (nearby)

    @property
    def live(self):
        return self.code is not None

    def wire(self):
        if self.code is None and self.ended is None:
            return None
        p = self.pending
        return {"code": self.code, "for_s": int(CODE_S), "tries_left": self.tries, "port": self.port,
                "advertised": bool(self.mdns and self.mdns.poll() is None), "ended": self.ended, "error": self.error,
                "key": self.key, "pending": {"fingerprint": p["key"].fingerprint(), "comment": p["key"].comment,
                                             "peer": p["peer"]} if p else None}

    def start(self):
        """A code, and the listener for it. (ok, error)."""
        self.stop(None, quiet=True)
        self.ended = self.error = self.key = None
        self.spent = 0
        self.networks = local_networks()
        try:
            self.listener = self.listen()
        except OSError as e:
            self.ended, self.error = "error", "port_busy" if e.errno == errno.EADDRINUSE else str(e)[:200]
            self.log("devmode_enroll", started=False, error=self.error)
            return False, self.error
        self.port = self.listener.getsockname()[1]
        self.sel.register(self.listener, selectors.EVENT_READ, ("dev", self.accept))
        self.next_code("start")
        self.advertise()
        return True, None

    def listen(self):
        """TCP on every address, IPv6 too where there is one."""
        if socket.has_dualstack_ipv6():
            try:
                s = socket.create_server((self.bind, self.want_port), family=socket.AF_INET6,
                                         dualstack_ipv6=True)
                s.setblocking(False)
                return s
            except OSError as e:
                if e.errno == errno.EADDRINUSE:
                    raise
        s = socket.create_server((self.bind, self.want_port))
        s.setblocking(False)
        return s

    def next_code(self, why):
        self.code = new_code()
        self.n += 1
        self.tries = CODE_TRIES
        self.until = self.clock() + CODE_S
        n = self.n
        self.after(CODE_S, lambda: self.expire(n))
        self.log("devmode_enroll", code_n=n, why=why, for_s=CODE_S, port=self.port)  # never the code

    def advertise(self):
        name = f"Couchmix on {self.host}"[:63]
        try:
            self.mdns = subprocess.Popen([*self.publish, "-s", name, SERVICE_TYPE, str(self.port),
                                          f"user={self.user}", "v=1"], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self.mdns = None
            self.log("devmode_mdns", ok=False, error=str(e)[:200])

    def expire(self, n):
        if self.live and not self.pending and self.n == n:
            self.stop("expired")
            self.changed()

    def stop(self, why, quiet=False):
        """The code gone, the listener closed, the record withdrawn. why
        is what the state says (None: nothing, as asked)."""
        was = self.live
        self.code = None
        self.until = None
        if self.pending:
            # A key waiting on the TV that nobody added: not added.
            p, self.pending = self.pending, None
            self.reply_and_close(p["sock"], {"ok": False, "error": "declined"})
        if self.listener:
            try:
                self.sel.unregister(self.listener)
            except (KeyError, ValueError):
                pass
            self.listener.close()
            self.listener = None
        for s in list(self.conns):
            self.drop(s)
        if self.mdns:
            self.mdns.terminate()
            try:
                self.mdns.wait(2)
            except subprocess.TimeoutExpired:
                self.mdns.kill()
                self.mdns.wait()
            self.mdns = None
        if was:
            self.ended = why  # how a code that was up ended (an earlier end is kept)
        if was and not quiet:
            self.log("devmode_enroll_end", why=why)

    def accept(self, mask):
        try:
            s, peer = self.listener.accept()
        except (OSError, AttributeError):
            return
        s.setblocking(False)
        if not nearby(peer[0], self.networks):
            self.log("devmode_enroll_try", peer=peer[0], result="not_nearby")
            self.reply_and_close(s, {"ok": False, "error": "not_nearby"})
            return
        if len(self.conns) >= CONNS_MAX or self.pending:
            self.reply_and_close(s, {"ok": False, "error": "busy"})
            return
        self.conn_n += 1
        n = self.conn_n
        self.conns[s] = {"buf": b"", "peer": peer[0], "n": n}
        self.sel.register(s, selectors.EVENT_READ, ("dev", lambda mask, s=s: self.read(s)))
        self.after(CONN_S, lambda: self.timeout(s, n))

    def timeout(self, s, n):
        c = self.conns.get(s)
        if c and c["n"] == n:
            self.log("devmode_enroll_try", peer=c["peer"], result="timeout")
            self.drop(s)

    def drop(self, s):
        if self.conns.pop(s, None) is not None:
            try:
                self.sel.unregister(s)
            except (KeyError, ValueError):
                pass
        s.close()

    @staticmethod
    def reply_and_close(s, msg):
        try:
            s.setblocking(True)
            s.settimeout(1.0)
            s.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass
        s.close()

    def read(self, s):
        c = self.conns.get(s)
        if c is None:
            return
        try:
            data = s.recv(65536)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            data = b""
        if not data:
            return self.drop(s)
        c["buf"] += data
        if b"\n" not in c["buf"] and len(c["buf"]) <= LINE_MAX:
            return
        # Its line, or too much without one: either way it's done here, and
        # out of the way before the try, which may stop everything.
        self.conns.pop(s, None)
        try:
            self.sel.unregister(s)
        except (KeyError, ValueError):
            pass
        if b"\n" not in c["buf"]:
            return self.reply_and_close(s, {"ok": False, "error": "bad_request", "detail": "too long"})
        reply = self.attempt(c["buf"].split(b"\n", 1)[0], c["peer"], s)
        if reply is not None:
            self.reply_and_close(s, reply)

    def attempt(self, line, peer, sock=None):
        """One try: the reply, or None when the key is on the TV, waiting
        for Add key (its connection kept for the answer). The key first,
        then the code."""
        now = self.clock()
        if not self.live:
            return {"ok": False, "error": "not_enrolling"}
        if self.pending:
            return {"ok": False, "error": "busy"}
        if self.last_try is not None and now - self.last_try < TRY_GAP_S:
            self.log("devmode_enroll_try", peer=peer, result="slow_down")
            return {"ok": False, "error": "slow_down"}
        self.last_try = now
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            msg = None
        if not isinstance(msg, dict) or not isinstance(msg.get("code"), str) or not isinstance(msg.get("key"), str):
            self.log("devmode_enroll_try", peer=peer, result="bad_request")
            return {"ok": False, "error": "bad_request"}
        try:
            key = devhelper.parse_key(msg["key"])
        except ValueError as e:
            self.log("devmode_enroll_try", peer=peer, result="bad_key", detail=str(e)[:200])
            return {"ok": False, "error": "bad_key", "detail": str(e)[:200]}
        code = "".join(ch for ch in msg["code"] if not ch.isspace())
        if not hmac.compare_digest(code.encode(), self.code.encode()):
            self.tries -= 1
            out = {"ok": False, "error": "wrong_code", "tries_left": max(0, self.tries)}
            self.log("devmode_enroll_try", peer=peer, result="wrong_code", tries_left=self.tries)
            if self.tries <= 0:
                self.spent += 1
                if self.spent >= CODES_MAX:
                    self.stop("too_many")
                else:
                    self.next_code("tries")
            self.changed()
            return out
        # The right code: the key goes on the TV, to be added there.
        self.log("devmode_enroll_try", peer=peer, result="pending", fingerprint=key.fingerprint(),
                 comment=key.comment)
        where = peer.split("%", 1)[0].removeprefix("::ffff:")
        self.pending = {"sock": sock, "key": key, "peer": where, "n": self.n}
        if sock is not None:
            try:
                sock.setblocking(True)
                sock.settimeout(1.0)
                sock.sendall((json.dumps({"ok": True, "pending": True, "fingerprint": key.fingerprint()}) + "\n")
                             .encode())
            except OSError:
                pass
        n = self.n
        self.after(CONFIRM_S, lambda: self.confirm_timeout(n))
        self.changed()
        return None

    def confirm_timeout(self, n):
        if self.pending and self.pending["n"] == n:
            self.log("devmode_enroll_answer", accept=False, why="timeout")
            self.decide(False)

    def decide(self, accept):
        """Add key (accept) or Don't add, on the TV: the key waiting there
        added or not, and the end of the code either way (whoever sent it
        knew it). (ok, error)."""
        p = self.pending
        if not p:
            return False, "not_pending"
        self.pending = None
        key = p["key"]
        if not accept:
            self.log("devmode_enroll_answer", accept=False, fingerprint=key.fingerprint())
            if p["sock"] is not None:
                self.reply_and_close(p["sock"], {"ok": False, "error": "declined"})
            self.stop("declined")
            self.changed()
            return True, None
        try:
            added = self.on_key(key)
        except OSError as e:
            self.log("devmode_enroll_try", peer=p["peer"], result="write_failed", error=str(e)[:200])
            if p["sock"] is not None:
                self.reply_and_close(p["sock"], {"ok": False, "error": "write_failed", "detail": str(e)[:200]})
            self.error = "write_failed"
            self.stop("error")
            self.changed()
            return True, None
        self.key = {"fingerprint": key.fingerprint(), "comment": key.comment, "added": added}
        self.log("devmode_enroll_answer", accept=True, peer=p["peer"], fingerprint=self.key["fingerprint"],
                 comment=key.comment, added=added)
        if p["sock"] is not None:
            self.reply_and_close(p["sock"], {"ok": True, "user": self.user, "host": self.host,
                                             "fingerprint": self.key["fingerprint"], "added": added})
        self.stop("enrolled")
        self.changed()
        return True, None


class DevMode:
    """The state, the jobs that turn it on and off (on a thread of their
    own: systemctl waits for the helper), and the Enroller."""

    def __init__(self, run, log, changed, sel, after, keys_path=None, paths=None, helper=HELPER, port=PORT,
                 publish=None, host=None, user=None, groups=None, clock=time.monotonic, bind=""):
        self.run, self.log, self.changed = run, log, changed
        self.after = after
        self.paths = paths or devhelper.Paths()
        self.helper = helper
        self.user = user or pwd.getpwuid(os.getuid()).pw_name
        self.keys_path = keys_path or os.path.join(os.path.expanduser("~"), ".ssh", "authorized_keys")
        self.host = host or socket.gethostname().split(".")[0]
        self.groups = groups
        self.lock = threading.Lock()
        self.status = {}
        self.busy = None
        self.error = None
        self.polling = False
        self.enroller = Enroller(sel, after, self.add_key, changed, log, self.user, self.host, port, publish, clock,
                                 bind)
        self.thread = None

    # ── the state ──
    def read(self):
        """Everything the state says, as it is now. Cheap: two files, one
        systemctl is-active."""
        s = devhelper.read_json(self.paths.state)
        why = devhelper.locked_why(self.user, self.paths, self.groups)
        available = os.path.exists(self.helper) or bool(why)
        r = None
        if available:  # elsewhere (the sims) SSH is nothing of developer mode's
            try:
                r = self.run(["systemctl", "is-active", "ssh.service"], capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        ssh = (r.stdout or "").strip() or None if r is not None else None
        x = s.get("extras") if isinstance(s.get("extras"), dict) else {}
        st = {"available": available, "on": bool(s.get("on")) or bool(why),
              "locked": why, "how": s.get("how") if s.get("how") in ("ui", "boot") else None, "ssh": ssh,
              "keys": devhelper.count_keys(self.keys_path),
              "extras": x.get("state") if x.get("state") in ("none", "installing", "installed", "failed") else "none",
              "extras_error": str(x["error"])[:300] if x.get("error") else None,
              "helper_error": str(s["error"])[:300] if s.get("error") else None}
        if why:
            st["extras"], st["extras_error"] = "none", None  # setup.sh's, not developer mode's
        with self.lock:
            self.status = st
        return st

    def poll(self):
        self.polling = False
        before = self.status
        if self.read() != before:
            self.changed()

    def wire(self):
        """The state's devmode. On the service's loop (publish), which is
        also where the extras' install is followed: read again every
        POLL_S while it goes."""
        with self.lock:
            st = dict(self.status)
            busy, error = self.busy, self.error
        if st.get("extras") == "installing" and not self.polling:
            self.polling = True
            self.after(POLL_S, self.poll)
        return {**st, "busy": busy, "error": error, "user": self.user, "host": self.host,
                "enroll": self.enroller.wire()}

    # ── on and off ──
    def turn(self, on):
        """(ok, error). The job goes on a thread; the state says how it went."""
        if self.busy:
            return False, "busy"
        st = self.read()  # as it is now: setup.sh may have marked it since
        if not st.get("available"):
            return False, "not_installed"
        if not on and st.get("locked"):
            return False, "locked"
        if on and st.get("locked"):
            return True, None  # on already, for good: nothing to do
        if not on:
            self.enroller.stop(None)
        with self.lock:
            self.busy, self.error = ("on" if on else "off"), None
        self.log("devmode_turn", on=on)
        self.thread = threading.Thread(target=self.job, args=(on,), name="devmode", daemon=True)
        self.thread.start()
        return True, None

    def job(self, on):
        err = None
        try:
            if not on:
                if devhelper.locked_why(self.user, self.paths, self.groups):
                    raise Locked()  # marked since: nothing goes
                # The keys go first, as this user: whatever the helper
                # manages after, nobody new gets in.
                for p in (self.keys_path, self.keys_path + "2"):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            r = self.run(["systemctl", "--no-ask-password", "start", UNIT.format("on" if on else "off")],
                         capture_output=True, text=True, timeout=JOB_S)
            if r.returncode != 0:
                text = (r.stderr or "").strip()
                if "not found" in text or "not loaded" in text:
                    err = "not_installed"
                elif "interactive authentication" in text.lower() or "access denied" in text.lower():
                    err = "not_allowed"
                else:
                    err = "failed"
                self.log("devmode_job", on=on, ok=False, rc=r.returncode, stderr=text[-300:])
        except subprocess.TimeoutExpired:
            err = "timeout"
        except Locked:
            err = "locked"
        except OSError as e:
            err = "failed"
            self.log("devmode_job", on=on, ok=False, error=str(e)[:200])
        st = self.read()
        if err is None and bool(st.get("on")) != on:
            err = "failed"  # the unit ran, and it isn't so
        if err is None:
            self.log("devmode_job", on=on, ok=True, ssh=st.get("ssh"), extras=st.get("extras"))
        with self.lock:
            self.busy, self.error = None, err
        self.changed()

    # ── enrolling ──
    def answer(self, accept):
        """Add key or Don't add, for a key waiting on the TV."""
        return self.enroller.decide(accept)

    def enroll(self, start):
        if not start:
            self.enroller.stop(None)
            self.enroller.ended = None
            return True, None
        st = self.status or self.read()
        if not st.get("on") or self.busy:
            return False, "not_on" if not st.get("on") else "busy"
        return self.enroller.start()

    def add_key(self, key):
        added = devhelper.add_key(self.keys_path, key)
        self.read()
        return added

    def close(self):
        self.enroller.stop(None, quiet=True)
        if self.thread:
            self.thread.join(1)
