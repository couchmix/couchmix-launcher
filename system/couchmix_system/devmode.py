"""Developer mode, as couchmix-system runs it.

Every console runs the same image: no SSH, and the console's user can't
sudo. Developer mode turns that on and off; a console from the image turns
it on at its first boot (devhelper's boot verb, how "default"), and the
household can turn it off in Settings, where it then stays. What needs
root is devhelper.py's, run as couchmix-devmode@on.service and
@off.service, which polkit lets this user start (devmode/install.sh); this
side keeps the state the launcher shows, starts those units, and pairs a
computer with the console.

Pairing: while developer mode is on (a locked console's too), this listens
on TCP port PORT, every address, for a computer's couchmix-dev pair. The
console's mDNS record (announce.py) says where. One JSON object per line,
each way:

  1. C->S {"pair": 1, "key": ssh public key line, "commit": sha256 hex of
     its nonce Nc, "name": what it calls itself (optional)}
  2. S->C {"ok": true, "id", "host_key": this console's ssh-ed25519 host
     key, "nonce": Ns, "user"}
  3. C->S {"reveal": Nc}
  4. S->C {"ok": true, "pending": true, "session", "for_s": PROMPT_S}, and
     the TV asks "Allow this computer?" with a 6-digit code made from both
     keys, the id and both nonces (pair_code).
  5. Later, on any connection: {"pair_wait": session}, held until the TV
     answers or the prompt runs out, then {"ok": true, "added", "user",
     "host", "id", "fingerprint"} or {"ok": false, "error": "declined" |
     "expired" | "unknown_session"}. An outcome is kept KEPT_S.

A LAN simulator advertises "sim": true and its nonstandard "ssh_port" in
replies 2 and 5. For a nonstandard SSH port, message 1 must include
"supports_ssh_port": true or the server returns "upgrade_cli". The simulator
keeps its host key, machine ID and authorized_keys in ~/couchmix/dev-sim.

The computer works out the same code and checks it against the one the
person reads off the TV; only then does it pin the host key and tell them
to choose Allow. Its nonce is committed to before it sees ours, so
something in between (a relay, or whatever answered the mDNS question)
can't steer both ends to one code: a mismatch is caught there. Allow, on
the TV, is the only thing that adds the key to this user's
~/.ssh/authorized_keys (written as parsed, never as sent), so nothing on
the network gets a key in without someone with the controller. The code
is never logged and never sent over the network.

Limits: one prompt at a time ("busy"), one new request a TRY_GAP_S from
anyone (shared, so more addresses don't buy more prompts), and after
MISSES_MAX prompts declined or run out in MISSES_S none for COOLDOWN_S
(slow_down, with retry_s); a connection has CONN_S for each line and
CONNS_MAX are open at once; only from this network (nearby: a private
(RFC 1918), unique local, link-local or loopback address, or one on a
network the console is on). None while the first-time setup runs
("in_setup"): the household hasn't got as far as the TV's prompts. The
other errors: not_on, bad_request, bad_key (with detail), bad_reveal,
not_nearby, no_host_key (no /etc/ssh/ssh_host_ed25519_key.pub yet), no_id
(no machine-id yet) and write_failed.

Who can turn it on: someone with the controller, in front of the TV, and
anything running as the console's user, which polkit lets start the
helper (the launcher is such a thing). Pairing keeps the network out; it
can't keep out code already running as that user.

A console set up by console/pi/setup.sh (the dev Pi), or whose user is in
the sudo group, has developer mode on for good ("locked"): off is refused
here and in the helper, and pairing only adds a key.

In the state ("devmode"):
  {"available": bool (the helper is installed), "on": bool, "locked": null |
   "setup.sh" | "sudo group" | "sim", "busy": null | "on" | "off", "how": null | "ui" |
   "boot" | "default", "ssh": "active" | "inactive" | ... | null, "keys": n,
   "user", "host", "extras": "none" | "installing" | "installed" | "failed",
   "extras_error", "error": null | why the last on or off didn't work,
   "pair": {"listening": bool, "port": 7979, "error": null | "port_busy" | str,
            "pending": null | {"code": "482913", "fingerprint", "comment", "name",
                               "peer", "for_s": seconds left} (on the TV),
            "last": null | {"result": "added" | "declined" | "expired" |
                            "write_failed", "fingerprint", "comment", "added": bool}}}
"""

import base64
import errno
import hashlib
import hmac
import ipaddress
import json
import math
import os
import pwd
import re
import secrets
import selectors
import socket
import subprocess
import threading
import time

from . import devhelper

PORT = 7979
CONN_S = 10.0  # a connection's time to send each line
CONNS_MAX = 4
TRY_GAP_S = 1.0  # one new pair request a second, from anyone
PROMPT_S = 300.0  # the TV's wait for Allow or Don't allow
KEPT_S = 600.0  # a session's outcome, kept for pair_wait after it's decided
MISSES_MAX = 5  # prompts declined or run out within MISSES_S before ...
MISSES_S = 600.0
COOLDOWN_S = 600.0  # ... no new ones for this long
NAME_MAX = 40
NETWORKS_S = 30.0  # the console's own networks read again at most this often (nearby)
LISTEN_RETRY_S = (5.0, 60.0)  # a listener that couldn't bind, tried again
LINE_MAX = devhelper.KEY_LINE_MAX + 512
SIM_SSH_POLL_S = 15.0  # notice a simulator sshd restart without frequent pre-auth connections
POLL_S = 2.0  # the state read again this often while something's under way
JOB_S = 120.0  # systemctl start's wait for the helper (on and off; the extras go on after on)
HELPER = "/usr/local/libexec/couchmix-devmode"
UNIT = "couchmix-devmode@{}.service"
HOST_KEY = "/etc/ssh/ssh_host_ed25519_key.pub"
HOWS = ("ui", "boot", "default")
HEX64 = re.compile(r"[0-9a-f]{64}")


class Locked(Exception):
    """Developer mode stays on here."""


# ── the code (dev/couchmix-dev works it out the same way) ──

def key_blob(line):
    """An OpenSSH public key line's key: its second field, base64-decoded."""
    return base64.b64decode(line.split()[1], validate=True)


def commit(nc):
    return hashlib.sha256(b"couchmix-pair-commit\0" + nc).hexdigest()


def lp(b):
    return len(b).to_bytes(4, "big") + b


def pair_code(client_blob, host_blob, console_id, nc, ns):
    """The six digits both ends show: everything the pairing binds, each
    length-prefixed so no two inputs run together."""
    d = hashlib.sha256(b"couchmix-pair-v1\0" + lp(client_blob) + lp(host_blob) + lp(console_id.encode())
                       + lp(nc) + lp(ns)).digest()
    return f"{int.from_bytes(d[:8], 'big') % 1_000_000:06d}"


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


def clean_name(name):
    """What a computer calls itself, as the TV shows it: printable, capped."""
    return "".join(ch for ch in name if ch.isprintable()).strip()[:NAME_MAX].strip()


class Pairer:
    """The pairing listener, its connections, the prompt on the TV and the
    sessions waiting on it. Lives on the service's loop: sel is its
    selector, after(s, fn) its timers. on_key(key) adds a key and says if
    it did; refusal() is why no pairing now ("not_on", "in_setup") or
    None; console_id() the id; changed() is news."""

    def __init__(self, sel, after, on_key, changed, log, user, host, refusal, console_id, port=PORT,
                 host_key=HOST_KEY, clock=time.monotonic, bind="", nonce=secrets.token_bytes, ssh_port=22, sim=False):
        self.sel, self.after, self.on_key, self.changed, self.log = sel, after, on_key, changed, log
        self.user, self.host, self.refusal, self.console_id = user, host, refusal, console_id
        self.ssh_port, self.sim = ssh_port, sim
        self.host_key, self.clock, self.bind, self.nonce = host_key, clock, bind, nonce
        self.want_port = self.port = port  # 0: any (tests), and port is the one it got
        self.wanted = False
        self.listener = None
        self.error = None
        self.retry_s = LISTEN_RETRY_S[0]
        self.retrying = False
        self.conns = {}  # socket -> {"buf", "peer", "n", "stage": first|reveal|after|wait, "hello", "session"}
        self.conn_n = 0
        self.last_try = None
        self.misses = []  # when prompts were declined or ran out, within MISSES_S
        self.cooldown_until = None
        self.networks = []  # the console's own (nearby), read as it opens and now and then after
        self.networks_at = None
        self.pending = None  # the prompt on the TV: {"session", "key", "code", "name", "peer", "until", "n"}
        self.prompt_n = 0
        self.sessions = {}  # session -> the reply pair_wait gets, or None while it's on the TV
        self.last = None

    @property
    def listening(self):
        return self.listener is not None

    def wire(self):
        p = self.pending
        return {"listening": self.listening, "port": self.port, "error": self.error,
                "pending": {"code": p["code"], "fingerprint": p["key"].fingerprint(), "comment": p["key"].comment,
                            "name": p["name"], "peer": "" if self.sim else p["peer"],
                            "for_s": max(0, math.ceil(p["until"] - self.clock()))} if p else None,
                "last": self.last}

    # ── the listener ──
    def want(self, on):
        """Listening while on; closed (and anything on the TV declined)
        while off. Cheap to call often."""
        if on:
            self.wanted = True
            if self.listener is None and not self.retrying:
                self.open()
        elif self.wanted or self.listener:
            self.close()

    def open(self):
        self.networks, self.networks_at = local_networks(), self.clock()
        try:
            self.listener = self.listen()
        except OSError as e:
            self.error = "port_busy" if e.errno == errno.EADDRINUSE else str(e)[:200]
            self.log("devmode_pair_listen", ok=False, error=self.error, retry_s=self.retry_s)
            self.retrying = True
            self.after(self.retry_s, self.retry)
            self.retry_s = min(LISTEN_RETRY_S[1], self.retry_s * 2)
            return
        self.error = None
        self.retry_s = LISTEN_RETRY_S[0]
        self.port = self.listener.getsockname()[1]
        self.sel.register(self.listener, selectors.EVENT_READ, ("dev", self.accept))
        self.log("devmode_pair_listen", ok=True, port=self.port)

    def retry(self):
        self.retrying = False
        if self.wanted and self.listener is None:
            self.open()
            self.changed()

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

    def close(self):
        """The listener closed, its connections dropped, and a prompt on
        the TV declined (nobody allowed it)."""
        self.wanted = False
        if self.pending:
            p, self.pending = self.pending, None
            self.log("devmode_pair_answer", accept=False, why="closed", fingerprint=p["key"].fingerprint())
            self.last = {"result": "declined", "fingerprint": p["key"].fingerprint(), "comment": p["key"].comment,
                         "added": False}
            self.settle(p["session"], {"ok": False, "error": "declined"})
        if self.listener:
            try:
                self.sel.unregister(self.listener)
            except (KeyError, ValueError):
                pass
            self.listener.close()
            self.listener = None
            self.port = self.want_port
            self.log("devmode_pair_listen", ok=False, closed=True)
        for s in list(self.conns):
            self.finish(s, {"ok": False, "error": "not_on"})
        self.error = None

    # ── connections ──
    def accept(self, mask):
        try:
            s, peer = self.listener.accept()
        except (OSError, AttributeError):
            return
        s.setblocking(False)
        addr = peer[0]
        if not nearby(addr, self.networks) and self.clock() - (self.networks_at or 0) >= NETWORKS_S:
            # A network joined since: the console's own are read again (not
            # more often than NETWORKS_S, whoever knocks).
            self.networks, self.networks_at = local_networks(), self.clock()
        if not nearby(addr, self.networks):
            self.log("devmode_pair_try", peer=addr, result="not_nearby")
            self.reply_and_close(s, {"ok": False, "error": "not_nearby"})
            return
        if len(self.conns) >= CONNS_MAX:
            self.reply_and_close(s, {"ok": False, "error": "busy"})
            return
        self.conns[s] = {"buf": b"", "peer": addr, "n": None, "stage": "first", "hello": None, "session": None}
        self.sel.register(s, selectors.EVENT_READ, ("dev", lambda mask, s=s: self.read(s)))
        self.renew(s)

    def renew(self, s):
        """CONN_S for its next line."""
        self.conn_n += 1
        n = self.conns[s]["n"] = self.conn_n
        self.after(CONN_S, lambda: self.timeout(s, n))

    def timeout(self, s, n):
        c = self.conns.get(s)
        if c and c["n"] == n and c["stage"] != "wait":
            self.log("devmode_pair_try", peer=c["peer"], result="timeout")
            self.drop(s)

    def drop(self, s):
        if self.conns.pop(s, None) is not None:
            try:
                self.sel.unregister(s)
            except (KeyError, ValueError):
                pass
        s.close()

    def finish(self, s, msg):
        """The last reply on a connection, and its end."""
        self.conns.pop(s, None)
        try:
            self.sel.unregister(s)
        except (KeyError, ValueError):
            pass
        self.reply_and_close(s, msg)

    @staticmethod
    def say(s, msg):
        """One reply on a connection that stays open: it's small, so a
        moment's blocking send."""
        try:
            s.setblocking(True)
            s.settimeout(1.0)
            s.sendall((json.dumps(msg) + "\n").encode())
            s.setblocking(False)
            return True
        except OSError:
            return False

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
        if c["stage"] == "wait":
            return  # waiting for the TV: nothing more is read
        c["buf"] += data
        while self.conns.get(s) is c and c["stage"] != "wait":
            if b"\n" not in c["buf"]:
                if len(c["buf"]) > LINE_MAX:
                    self.finish(s, {"ok": False, "error": "bad_request", "detail": "too long"})
                return
            line, c["buf"] = c["buf"].split(b"\n", 1)
            if len(line) > LINE_MAX:
                return self.finish(s, {"ok": False, "error": "bad_request", "detail": "too long"})
            self.line(s, c, line)

    def line(self, s, c, line):
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            msg = None
        if not isinstance(msg, dict):
            self.log("devmode_pair_try", peer=c["peer"], result="bad_request")
            return self.finish(s, {"ok": False, "error": "bad_request"})
        if "pair_wait" in msg and c["stage"] in ("first", "after"):
            return self.wait(s, c, msg["pair_wait"])
        if c["stage"] == "first" and "pair" in msg:
            reply = self.hello(c, msg)
            nxt = "reveal"
        elif c["stage"] == "reveal" and "reveal" in msg:
            reply = self.reveal(c, msg)
            nxt = "after"
        else:
            self.log("devmode_pair_try", peer=c["peer"], result="bad_request", stage=c["stage"])
            return self.finish(s, {"ok": False, "error": "bad_request"})
        if not reply.get("ok"):
            return self.finish(s, reply)
        c["stage"] = nxt
        if not self.say(s, reply):
            return self.drop(s)
        self.renew(s)

    # ── the messages ──
    def connection_fields(self):
        """Optional fields shared by the hello and the final approved result."""
        fields = {}
        if self.ssh_port != 22:
            fields["ssh_port"] = self.ssh_port
        if self.sim:
            fields["sim"] = True
        return fields

    def hello(self, c, msg):
        """Message 1: the computer's key and its commitment. The refusals
        that cost nothing first, then the try (counted), then the key."""
        peer = c["peer"]
        why = self.refusal()
        if why:
            self.log("devmode_pair_try", peer=peer, result=why)
            return {"ok": False, "error": why}
        if self.ssh_port != 22 and msg.get("supports_ssh_port") is not True:
            self.log("devmode_pair_try", peer=peer, result="upgrade_cli")
            return {"ok": False, "error": "upgrade_cli",
                    "detail": "Update couchmix CLI to pair with a simulator on a custom SSH port."}
        now = self.clock()
        if self.cooldown_until is not None and now < self.cooldown_until:
            self.log("devmode_pair_try", peer=peer, result="slow_down", cooldown=True)
            return {"ok": False, "error": "slow_down", "retry_s": math.ceil(self.cooldown_until - now)}
        if self.pending:
            self.log("devmode_pair_try", peer=peer, result="busy")
            return {"ok": False, "error": "busy"}
        if self.last_try is not None and now - self.last_try < TRY_GAP_S:
            self.log("devmode_pair_try", peer=peer, result="slow_down")
            return {"ok": False, "error": "slow_down", "retry_s": math.ceil(TRY_GAP_S - (now - self.last_try))}
        self.last_try = now
        name = msg.get("name")
        if msg.get("pair") != 1 or isinstance(msg.get("pair"), bool) or not isinstance(msg.get("key"), str) \
                or not isinstance(msg.get("commit"), str) or not HEX64.fullmatch(msg["commit"]) \
                or not (name is None or isinstance(name, str)):
            self.log("devmode_pair_try", peer=peer, result="bad_request")
            return {"ok": False, "error": "bad_request"}
        try:
            key = devhelper.parse_key(msg["key"])
        except ValueError as e:
            self.log("devmode_pair_try", peer=peer, result="bad_key", detail=str(e)[:200])
            return {"ok": False, "error": "bad_key", "detail": str(e)[:200]}
        host = self.read_host_key()
        if host is None:
            self.log("devmode_pair_try", peer=peer, result="no_host_key", path=self.host_key)
            return {"ok": False, "error": "no_host_key"}
        cid = self.console_id()
        if not cid:
            self.log("devmode_pair_try", peer=peer, result="no_id")
            return {"ok": False, "error": "no_id"}
        ns = self.nonce(32)
        c["hello"] = {"key": key, "commit": msg["commit"], "name": clean_name(name or ""), "host": host,
                      "id": cid, "ns": ns}
        self.log("devmode_pair_try", peer=peer, result="hello", fingerprint=key.fingerprint(), comment=key.comment)
        return {"ok": True, "id": cid, "host_key": f"{host.kind} {base64.b64encode(host.blob).decode()}",
                "nonce": ns.hex(), "user": self.user, **self.connection_fields()}

    def read_host_key(self):
        """sshd's ed25519 host key (world-readable), or None: none yet, or
        not one."""
        try:
            with open(self.host_key) as f:
                k = devhelper.parse_key(f.read(devhelper.KEY_LINE_MAX + 1))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return k if k.kind == "ssh-ed25519" else None

    def reveal(self, c, msg):
        """Message 3: the computer's nonce, which must be the one it
        committed to. Then the prompt goes on the TV."""
        h, peer = c["hello"], c["peer"]
        r = msg.get("reveal")
        if not isinstance(r, str) or not HEX64.fullmatch(r):
            self.log("devmode_pair_try", peer=peer, result="bad_request", stage="reveal")
            return {"ok": False, "error": "bad_request"}
        nc = bytes.fromhex(r)
        if not hmac.compare_digest(commit(nc), h["commit"]):
            self.log("devmode_pair_try", peer=peer, result="bad_reveal")
            return {"ok": False, "error": "bad_reveal"}
        why = self.refusal()
        if why:
            self.log("devmode_pair_try", peer=peer, result=why, stage="reveal")
            return {"ok": False, "error": why}
        if self.pending:  # another computer's prompt went up meanwhile
            self.log("devmode_pair_try", peer=peer, result="busy", stage="reveal")
            return {"ok": False, "error": "busy"}
        key = h["key"]
        session = secrets.token_hex(16)
        self.prompt_n += 1
        n = self.prompt_n
        self.pending = {"session": session, "key": key, "name": h["name"], "n": n,
                        "code": pair_code(key.blob, h["host"].blob, h["id"], nc, h["ns"]),
                        "peer": peer.split("%", 1)[0].removeprefix("::ffff:"), "until": self.clock() + PROMPT_S}
        self.sessions[session] = None
        self.after(PROMPT_S, lambda: self.expire(n))
        # Never the code.
        self.log("devmode_pair_prompt", peer=peer, fingerprint=key.fingerprint(), comment=key.comment,
                 name=h["name"], for_s=PROMPT_S)
        self.changed()
        return {"ok": True, "pending": True, "session": session, "for_s": int(PROMPT_S)}

    def wait(self, s, c, session):
        """Message 5: the outcome, now if it's decided, else once it is."""
        if not isinstance(session, str):
            return self.finish(s, {"ok": False, "error": "bad_request"})
        if session not in self.sessions:
            self.log("devmode_pair_try", peer=c["peer"], result="unknown_session")
            return self.finish(s, {"ok": False, "error": "unknown_session"})
        reply = self.sessions[session]
        if reply is not None:
            return self.finish(s, reply)
        c["stage"], c["session"] = "wait", session

    # ── the TV's answer ──
    def expire(self, n):
        p = self.pending
        if p and p["n"] == n:
            self.pending = None
            self.log("devmode_pair_answer", accept=False, why="expired", fingerprint=p["key"].fingerprint())
            self.last = {"result": "expired", "fingerprint": p["key"].fingerprint(), "comment": p["key"].comment,
                         "added": False}
            self.miss()
            self.settle(p["session"], {"ok": False, "error": "expired"})
            self.changed()

    def decide(self, accept):
        """Allow (accept) or Don't allow, on the TV, for the computer
        waiting there. (ok, error)."""
        p = self.pending
        if not p:
            return False, "not_pending"
        self.pending = None
        key = p["key"]
        fp = key.fingerprint()
        if not accept:
            self.log("devmode_pair_answer", accept=False, fingerprint=fp)
            self.last = {"result": "declined", "fingerprint": fp, "comment": key.comment, "added": False}
            self.miss()
            self.settle(p["session"], {"ok": False, "error": "declined"})
            self.changed()
            return True, None
        try:
            added = self.on_key(key)
        except OSError as e:
            self.log("devmode_pair_answer", accept=True, peer=p["peer"], result="write_failed", error=str(e)[:200])
            self.last = {"result": "write_failed", "fingerprint": fp, "comment": key.comment, "added": False}
            self.settle(p["session"], {"ok": False, "error": "write_failed", "detail": str(e)[:200]})
            self.changed()
            return True, None
        self.log("devmode_pair_answer", accept=True, peer=p["peer"], fingerprint=fp, comment=key.comment,
                 name=p["name"], added=added)
        self.last = {"result": "added", "fingerprint": fp, "comment": key.comment, "added": added}
        self.settle(p["session"], {"ok": True, "added": added, "user": self.user, "host": self.host,
                                   "id": self.console_id(), "fingerprint": fp, **self.connection_fields()})
        self.changed()
        return True, None

    def miss(self):
        """A prompt declined or run out: MISSES_MAX of those in MISSES_S
        and the TV gets a rest."""
        now = self.clock()
        self.misses = [t for t in self.misses if now - t < MISSES_S] + [now]
        if len(self.misses) >= MISSES_MAX:
            self.misses = []
            self.cooldown_until = now + COOLDOWN_S
            self.log("devmode_pair_cooldown", for_s=COOLDOWN_S)

    def settle(self, session, reply):
        """A session's outcome: to whoever's waiting on it, and kept KEPT_S
        for whoever asks after."""
        self.sessions[session] = reply
        for s, c in list(self.conns.items()):
            if c["stage"] == "wait" and c["session"] == session:
                self.finish(s, reply)
        self.after(KEPT_S, lambda: self.sessions.pop(session, None))


class DevMode:
    """The state, the jobs that turn it on and off (on a thread of their
    own: systemctl waits for the helper), and the Pairer, which listens
    while it's on (sync, on the loop)."""

    def __init__(self, run, log, changed, sel, after, keys_path=None, paths=None, helper=HELPER, port=PORT,
                 host=None, user=None, groups=None, clock=time.monotonic, bind="", host_key=HOST_KEY,
                 console_id=lambda: None, in_setup=lambda: False, nonce=secrets.token_bytes, sim=False, ssh_port=22):
        self.run, self.log, self.changed = run, log, changed
        self.after = after
        self.sim = sim
        self.paths = paths or devhelper.Paths()
        self.helper = helper
        self.user = user or pwd.getpwuid(os.getuid()).pw_name
        self.keys_path = keys_path or os.path.join(os.path.expanduser("~"), ".ssh", "authorized_keys")
        self.host = host or socket.gethostname().split(".")[0]
        self.groups = groups
        self.in_setup = in_setup
        self.lock = threading.Lock()
        self.status = {}
        self.busy = None
        self.error = None
        self.polling = False
        self.pairer = Pairer(sel, after, self.add_key, changed, log, self.user, self.host, self.refusal, console_id,
                             port, host_key, clock, bind, nonce, ssh_port=ssh_port, sim=sim)
        self.thread = None

    # ── the state ──
    def read(self):
        """Read the current SSH service state and authorized key count."""
        if self.sim:
            try:
                with socket.create_connection(("127.0.0.1", self.pairer.ssh_port), timeout=0.2):
                    ssh = "active"
            except OSError:
                ssh = "inactive"
            st = {"available": True, "on": True, "locked": "sim", "ssh": ssh,
                  "keys": devhelper.count_keys(self.keys_path), "how": None,
                  "extras": "none", "extras_error": None, "helper_error": None}
        else:
            st = self.read_hardware()
        with self.lock:
            self.status = st
        return st

    def read_hardware(self):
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
              "locked": why, "how": s.get("how") if s.get("how") in HOWS else None, "ssh": ssh,
              "keys": devhelper.count_keys(self.keys_path),
              "extras": x.get("state") if x.get("state") in ("none", "installing", "installed", "failed") else "none",
              "extras_error": str(x["error"])[:300] if x.get("error") else None,
              "helper_error": str(s["error"])[:300] if s.get("error") else None}
        if why:
            st["extras"], st["extras_error"] = "none", None  # setup.sh's, not developer mode's
        return st

    def poll(self):
        self.polling = False
        before = self.status
        if self.read() != before:
            self.changed()
        self.schedule_poll()

    def schedule_poll(self):
        if not self.polling and (self.sim or self.status.get("extras") == "installing"):
            self.polling = True
            self.after(SIM_SSH_POLL_S if self.sim else POLL_S, self.poll)

    def sync(self):
        """On the loop, whenever the state may have moved: the pairing
        listener up while developer mode is on, closed while it's off or
        going off."""
        with self.lock:
            on, busy = bool(self.status.get("on")), self.busy
        self.pairer.want(on and busy != "off")

    @property
    def listening(self):
        return self.pairer.listening

    def refusal(self):
        """Why a computer can't pair now, or None."""
        if not self.status.get("on"):
            return "not_on"
        if self.in_setup():
            return "in_setup"
        return None

    def wire(self):
        """Developer mode state for the launcher, including ongoing status updates."""
        with self.lock:
            st = dict(self.status)
            busy, error = self.busy, self.error
        self.schedule_poll()
        return {**st, "busy": busy, "error": error, "user": self.user, "host": self.host,
                "pair": self.pairer.wire()}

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
            self.pairer.want(False)  # nobody new pairs while it goes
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

    # ── pairing ──
    def answer(self, accept):
        """Allow or Don't allow, for the computer waiting on the TV."""
        return self.pairer.decide(accept)

    def add_key(self, key):
        added = devhelper.add_key(self.keys_path, key)
        self.read()
        return added

    def close(self):
        self.pairer.close()
        if self.thread:
            self.thread.join(1)
