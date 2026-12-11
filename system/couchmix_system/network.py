"""Wi-Fi and Ethernet, through NetworkManager's nmcli.

The launcher only draws; this joins, forgets and reads. nmcli talks to
NetworkManager over D-Bus, so this needs no library beyond Python's own,
and it's allowed to as the console's user: polkit lets the user of the
active local session change system connections (Debian's rule for the sudo
and netdev groups) and control the network, and the image builder installs
a rule that lets the console's user do the same from its user services
whatever the session (50-couchmix-network.rules).

What it reads, each time something changes (nmcli monitor, the service's
loop) and every minute: the devices (the first Wi-Fi and the first
Ethernet), the saved connections and which is up, NetworkManager's
connectivity (full, limited, portal, none, unknown), and the networks
nearby from its last scan, one per name, strongest first. A scan is asked
for only while someone's looking (the launcher's Network screen). And the
console's addresses (addresses: `ip -o addr`), for Settings > About and
the state's identity: IPv4 first, then global and unique local IPv6 ones,
never loopback, link-local or a temporary (privacy) one.

Joining never cuts the console off:
  - A network with a new password gets a connection of its own, made with
    autoconnect off and named couchmix-trial-<name>, and the one in use
    is left alone until the new one works.
  - It works once NetworkManager has it up and, if the console was online
    before, the internet is there: NetworkManager's own check says full,
    or, where NetworkManager doesn't check at all (the Pi: no
    [connectivity] in its configuration, so it says full for any network
    with a route), a probe of our own does. A check that fails or doesn't
    answer is not a yes.
  - It worked: autoconnect on, any older saved connection for the same
    network is removed, and the new one is named as the network, so it's
    there after a reboot (NetworkManager saves it; on the Pi, as a netplan
    file). Connections for other networks stay as they were.
  - It failed: the trial connection is deleted and the network that was in
    use is brought back, for as long as that takes (the way back, below).
    A trial left by a crash is cleared at the next start, unless it's up
    and online: then it's kept.
  - Forgetting deletes every saved connection for that name.

The way back (found hands-on: after a wrong password on
Azule-guest, Azule's access point, the same radio, refused the console for
108 s. We gave NetworkManager's own autoconnect 20 s, then started its
attempt over with `nmcli -w 45 con up`, and when that wait ran out said
Azule hadn't come back, with NetworkManager still at it):
  - NetworkManager's state is followed, not nmcli's exit code: the old
    connection is looked at every second (every 5 s once it's been long).
  - While NetworkManager is activating it, it's left to it: a con up over
    it starts it over, another drop and association.
  - When nothing is (NetworkManager's attempt ended, or its autoconnect
    never started, or is blocked: its retries used up, or "no secrets"
    once its tries at associating ran out, which blocks it until a secret
    agent registers), it's asked for with `nmcli -w 0 con up`: no wait,
    and nmcli registers an agent, which clears that block. First 5 s after
    the trial went (the Pi's autoconnect started in 2.8 s), then 10, 20,
    40 and every 60 s after each attempt of NetworkManager's ends.
  - It ends only when the old network is up again, the Wi-Fi is up on
    another saved network (NetworkManager's choice; on another connection
    for the same name, that's being back), the old connection is gone
    (deleted from elsewhere: fallback_failed, its only failure), a join
    takes over (one that gets as far as bringing a connection up: one
    that fails before that, a saved WEP network say, leaves it going), a
    forget of the old network, or the service stops.
  - Stopping, it asks for the old network once more if nothing is
    activating it or another network (NetworkManager is otherwise left
    at it), and writes it down (back_file, in the runtime directory): a
    couchmix-system started again carries on with it while the Wi-Fi is
    down. A reboot starts NetworkManager afresh, and the file goes.
  - It's never reported failed while anything is still trying.
  - Meanwhile the job is falling_back, with following true, and the
    state's back is the old network's name: another join or forget may
    start. A join takes over as above; a forget of another network
    leaves it going, with nothing but back to show it. A join of the
    network on its way back follows it rather than starting it over. slow
    (past 20 s) and long (past 3 minutes), with in_range (its name in the
    last scan), let the launcher say how it's going.

A join of a saved network NetworkManager is bringing up already (its
autoconnect) follows that attempt too, rather than starting it over, but
only that one: if it ends without the network, the join tries itself as
any join does, and says why it failed (a saved password that's wrong
now, the router's changed).

Errors are a word the launcher turns into a sentence: wrong_password,
timed_out, out_of_range, no_internet, portal, needs_password, unsupported
(WEP and 802.1X networks), no_wifi, failed.

The slow work (a join takes seconds, nmcli itself 20-50 ms a call on the
Pi) runs on a thread of its own, one job at a time; the service's loop is
told (changed) when there's something new to publish. Passwords are never
logged; nmcli is given one on its command line for a moment, as
`nmcli dev wifi connect` is.
"""

import http.client
import ipaddress
import json
import os
import queue
import subprocess
import threading
import time
import urllib.parse

CALL_S = 15.0  # a quick nmcli call's timeout
JOIN_S = 45  # nmcli -w for bringing a connection up
CHECK_S = 10.0  # the connectivity check after a join, given this long to say full
CHECK_CALL_S = 25.0  # one `nmcli networking connectivity check`: NetworkManager's own takes up to 20 s
# The way back (the module's docstring). Seconds.
BACK_TICK_S = (1.0, 5.0)  # NetworkManager's state looked at this often; the second once it's long
BACK_AGAIN_S = (5, 10, 20, 40, 60)  # nothing activating it this long: con up; the last for every one after
BACK_SLOW_S = 20.0  # "Still trying to get back on X" (it usually takes 3-10 s)
BACK_LONG_S = 180.0  # what to do, said (on 10-06 the access point refused the console for 108 s)
# Our own connectivity check, where NetworkManager has none (its
# ConnectivityCheckAvailable is false): NetworkManager's GNOME URL and
# answer. Any other answer is a portal; none is limited.
PROBE_URL = "http://nmcheck.gnome.org/check_network_status.txt"
PROBE_SAYS = "NetworkManager is online"
PROBE_S = 5.0
PROBE_EVERY_S = 300.0  # the network in use probed again this often (and whenever it changes)
SCAN_WAIT_S = 4.0  # a rescan's results take a few seconds to come in
SCAN_EVERY_S = 10.0  # at most one scan this often
TRIAL = "couchmix-trial-"
WIFI_TYPES = ("802-11-wireless", "wifi")
CONNECTIVITY = ("full", "limited", "portal", "none", "unknown")
SSID_MAX = 32  # bytes
ULA = ipaddress.ip_network("fc00::/7")  # unique local IPv6: a home's own, as an IPv4 192.168 is
# NetworkManager NMDeviceState / NMDeviceStateReason values used to distinguish
# a real wrong password (supplicant disconnect during 4-way handshake) from an
# association timeout on a weak link (both end with (7) no-secrets in nmcli).
NM_STATE_DISCONNECTED = 30
NM_STATE_PREPARE = 40
NM_STATE_CONFIG = 50
NM_STATE_NEED_AUTH = 60
NM_STATE_FAILED = 120
NM_REASON_NONE = 0
NM_REASON_NO_SECRETS = 7
NM_REASON_SUPPLICANT_DISCONNECT = 8
NM_REASON_SUPPLICANT_TIMEOUT = 10


def split(line):
    """One line of nmcli's terse output (-t): fields split at the colons
    that aren't escaped, and \\: and \\\\ unescaped."""
    out, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def kind_of(security):
    """What a network's SECURITY column means for joining it: open, psk
    (WPA and WPA2, and WPA3 alongside them), sae (WPA3 alone), or
    unsupported (WEP, 802.1X: neither has a way in from a pad)."""
    s = (security or "").upper().split()
    if not s or s == ["--"]:
        return "open"
    if "802.1X" in s or "WEP" in s:
        return "unsupported"
    if "WPA3" in s and not ({"WPA1", "WPA2", "WPA"} & set(s)):
        return "sae"
    return "psk"


def password_ok(pw):
    """A WPA passphrase: 8 to 63 printable ASCII characters, or 64 hex
    digits (the key itself)."""
    if not isinstance(pw, str):
        return False
    if len(pw) == 64:
        return all(c in "0123456789abcdefABCDEF" for c in pw)
    return 8 <= len(pw) <= 63 and all(" " <= c <= "~" for c in pw)


def ssid_ok(ssid):
    return isinstance(ssid, str) and ssid != "" and len(ssid.encode()) <= SSID_MAX and ssid.isprintable()


def addresses(run=subprocess.run):
    """The console's addresses, from `ip -o addr` (iproute2, on every
    console; a few ms): IPv4 first, then global and unique local IPv6, in
    the kernel's order, each once. [] if ip can't be run."""
    try:
        r = run(["ip", "-o", "addr", "show"], capture_output=True, text=True, timeout=CALL_S)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return parse_addresses(r.stdout) if r.returncode == 0 else []


def parse_addresses(text):
    v4, v6 = [], []
    for line in text.splitlines():
        f = line.replace("\\", " ").split()
        if len(f) < 4 or f[2] not in ("inet", "inet6"):
            continue
        flags = set(f[4:])
        if flags & {"temporary", "tentative", "dadfailed", "deprecated"}:
            continue
        try:
            ip = ipaddress.ip_interface(f[3]).ip
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            continue
        if ip.version == 6 and not (ip.is_global or ip in ULA):
            continue
        out = v4 if ip.version == 4 else v6
        if str(ip) not in out:
            out.append(str(ip))
    return v4 + v6


def probe(url=PROBE_URL, timeout=PROBE_S):
    """One look at the internet, as NetworkManager's check does it: full,
    portal (some other answer: a sign-in page) or limited (none)."""
    u = urllib.parse.urlsplit(url)
    try:
        c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        try:
            c.request("GET", u.path or "/", headers={"Connection": "close", "User-Agent": "couchmix"})
            r = c.getresponse()
            body = r.read(512)
        finally:
            c.close()
    except (OSError, http.client.HTTPException, ValueError):
        return "limited"
    if r.status == 200 and body.decode("utf-8", "replace").strip().startswith(PROBE_SAYS):
        return "full"
    return "portal"


def parse_state_changes(text, path=None):
    """(new_state, old_state, reason) tuples from dbus-monitor's output for
    org.freedesktop.NetworkManager.Device.StateChanged."""
    out = []
    want = False
    nums = []
    for line in (text or "").splitlines():
        if not line.startswith((" ", "\t")):
            if want and len(nums) >= 3:
                out.append(tuple(nums[:3]))
            want = ("interface=org.freedesktop.NetworkManager.Device;" in line
                    and "member=StateChanged" in line
                    and (not path or f"path={path};" in line))
            nums = []
        elif want:
            parts = line.split()
            if len(parts) == 2 and parts[0] == "uint32" and parts[1].isdigit():
                nums.append(int(parts[1]))
    if want and len(nums) >= 3:
        out.append(tuple(nums[:3]))
    return out


def association_timed_out(states, has_psk=False):
    """True when NetworkManager's Device.StateChanged sequence shows activation
    failed with (7) no-secrets after its association timer expired rather than
    after a supplicant/4-way-handshake rejection.

    On a wrong password NetworkManager logs "disconnected during association,
    asking for new key" and emits config(50) -> need-auth(60) with reason
    SUPPLICANT_DISCONNECT(8), then need-auth(60) -> failed(120) with reason
    NO_SECRETS(7). When association times out (weak signal or AP rejecting
    association before the 4-way handshake), NetworkManager logs "association
    took too long" and emits config(50) -> need-auth(60) with reason NONE(0)
    (after the initial secrets fetch already passed need-auth -> prepare), then
    need-auth(60) -> failed(120) with reason NO_SECRETS(7).
    """
    if not states:
        return False
    fail_idx = next((i for i, (new, old, reason) in enumerate(states)
                     if new == NM_STATE_FAILED and old == NM_STATE_NEED_AUTH
                     and reason == NM_REASON_NO_SECRETS), None)
    if fail_idx is None:
        return False
    attempt = states[:fail_idx]
    last_disc = max((i for i, (new, _, _) in enumerate(attempt) if new == NM_STATE_DISCONNECTED), default=-1)
    attempt = attempt[last_disc + 1:]
    last_auth = next(((new, old, reason) for new, old, reason in reversed(attempt)
                      if new == NM_STATE_NEED_AUTH and old == NM_STATE_CONFIG), None)
    if last_auth is None:
        return False
    reason = last_auth[2]
    if reason == NM_REASON_SUPPLICANT_DISCONNECT:
        return False
    if reason == NM_REASON_SUPPLICANT_TIMEOUT:
        return True
    if reason != NM_REASON_NONE:
        return False
    return has_psk or any(new == NM_STATE_PREPARE and old == NM_STATE_NEED_AUTH for new, old, _ in attempt)


def classify(rc, err, states=None, has_psk=False):
    """Why a connection didn't come up, from nmcli's exit code, words
    (it says NetworkManager's reason with its number: "(7) Secrets were
    required, but not provided"), and optional Device.StateChanged transitions
    observed during activation."""
    e = err or ""
    if rc == 10 or "No network with SSID" in e or "(53)" in e or "could not be found" in e:
        return "out_of_range"
    if "(7)" in e or "Secrets were required" in e:
        if association_timed_out(states, has_psk=has_psk):
            return "timed_out"
        return "wrong_password"
    if "(8)" in e or "supplicant" in e.lower():
        return "wrong_password"
    if "(5)" in e or "IP configuration" in e:
        return "no_internet"
    if rc == 3 or "Timeout" in e:
        return "out_of_range"
    return "failed"


class _StateWatch:
    """Watches NetworkManager Device.StateChanged signals on one device via
    dbus-monitor for the duration of a single `nmcli con up` call."""

    def __init__(self, nm, dev):
        self.nm = nm
        self.dev = dev
        self.path = None
        self.proc = None
        self.lines = []
        self.thread = None
        self.ready = threading.Event()
        self.failed = threading.Event()

    def __enter__(self):
        if not self.nm.dbus_monitor or self.nm.run is not subprocess.run:
            return self
        rc, out, _ = self.nm("-t", "-g", "GENERAL.DBUS-PATH", "dev", "show", self.dev)
        path = out.strip() if rc == 0 else ""
        if not path.startswith("/org/freedesktop/NetworkManager/Devices/"):
            return self
        self.path = path
        rule = (f"type='signal',path='{path}',"
                "interface='org.freedesktop.NetworkManager.Device',member='StateChanged'")
        try:
            self.proc = subprocess.Popen(
                [self.nm.dbus_monitor, "--system", rule],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=self.nm.env,
            )
        except OSError:
            self.proc = None
            return self
        self.thread = threading.Thread(target=self._read, name="nm-state-watch", daemon=True)
        self.thread.start()
        self.ready.wait(0.5)
        return self

    def _read(self):
        in_sc = False
        nums = []
        try:
            for line in self.proc.stdout:
                self.lines.append(line)
                if not self.ready.is_set():
                    self.ready.set()
                if not line.startswith((" ", "\t")):
                    in_sc = ("interface=org.freedesktop.NetworkManager.Device;" in line
                             and "member=StateChanged" in line
                             and f"path={self.path};" in line)
                    nums = []
                elif in_sc:
                    parts = line.split()
                    if len(parts) == 2 and parts[0] == "uint32" and parts[1].isdigit():
                        nums.append(int(parts[1]))
                        if len(nums) == 3:
                            if nums[0] == NM_STATE_FAILED:
                                self.failed.set()
                            in_sc = False
        except OSError:
            pass
        finally:
            self.ready.set()

    def stop(self, wait_failed=False):
        if self.proc is None:
            return []
        if wait_failed:
            self.failed.wait(0.15)
        try:
            self.proc.terminate()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                self.proc.kill()
                self.proc.wait(timeout=1.0)
            except OSError:
                pass
        if self.thread:
            self.thread.join(timeout=1.0)
        try:
            if self.proc.stdout:
                self.proc.stdout.close()
        except OSError:
            pass
        self.proc = None
        return parse_state_changes("".join(self.lines), path=self.path)

    def __exit__(self, *_):
        self.stop()


class Nmcli:
    """nmcli, run with English words (its errors are read) and a timeout.
    run is subprocess.run or a test's stand-in. Calls return (returncode,
    stdout, stderr); returncode None when there's no nmcli at all."""

    def __init__(self, path="nmcli", run=subprocess.run, dbus_send="dbus-send", dbus_monitor="dbus-monitor"):
        self.path, self.run, self.dbus_send, self.dbus_monitor = path, run, dbus_send, dbus_monitor
        self.env = {**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}

    def watch_states(self, dev):
        return _StateWatch(self, dev)

    def check_available(self):
        """NetworkManager's ConnectivityCheckAvailable: whether it checks for
        the internet at all. Without, it says full for any network with a
        default route. None when it can't be read."""
        try:
            r = self.run([self.dbus_send, "--system", "--print-reply", "--dest=org.freedesktop.NetworkManager",
                          "/org/freedesktop/NetworkManager", "org.freedesktop.DBus.Properties.Get",
                          "string:org.freedesktop.NetworkManager", "string:ConnectivityCheckAvailable"],
                         capture_output=True, text=True, timeout=CALL_S, env=self.env)
        except (OSError, subprocess.SubprocessError):
            return None
        words = (r.stdout or "").split() if r.returncode == 0 else []
        if "boolean" in words[:-1]:
            v = words[words.index("boolean") + 1]
            return True if v == "true" else False if v == "false" else None
        return None

    def __call__(self, *args, timeout=CALL_S):
        try:
            r = self.run([self.path, *map(str, args)], capture_output=True, text=True, timeout=timeout,
                         env=self.env)
        except FileNotFoundError:
            return None, "", "nmcli isn't installed"
        except subprocess.TimeoutExpired:
            return 124, "", "nmcli didn't answer"
        except OSError as e:
            return None, "", str(e)
        # nmcli warns on stderr when it and the daemon differ in version.
        err = "\n".join(ln for ln in (r.stderr or "").splitlines() if not ln.startswith("Warning: nmcli"))
        return r.returncode, r.stdout or "", err.strip()

    def rows(self, *args):
        rc, out, err = self(*args)
        if rc != 0:
            return None, err or f"nmcli said {rc}"
        return [split(ln) for ln in out.splitlines() if ln], None


class Network:
    """The state, and a thread that does the work. changed() is called (on
    that thread) whenever wire() has something new."""

    def __init__(self, nmcli, log, changed=lambda: None, scan_wait=SCAN_WAIT_S, probe=probe, back_file=None,
                 scanned=lambda: None, addresses=addresses):
        self.nm = nmcli
        self.addresses = addresses  # () -> the console's addresses, read with the rest
        self.log = log
        self.changed = changed
        self.scanned = scanned  # after each scan asked for: the Wi-Fi country looks at it (wificountry.py)
        self.scan_wait = scan_wait
        self.probe = probe
        self.check_on = None  # NetworkManager's ConnectivityCheckAvailable, as last read
        self.probed = None  # (what was probed: the network in use, when, the answer)
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.thread = None
        self.running = False
        self.ssid_of = {}  # uuid -> network name, read once each
        self.job_n = 0
        self.scan_asked = 0.0
        self.st = {"available": None, "error": None, "ethernet": None, "wifi": None, "connectivity": "unknown",
                   "networks": [], "saved": [], "scanning": False, "scanned": False, "job": None, "back": None,
                   "addresses": []}
        self.profiles = []  # [{"id", "uuid", "ssid", "autoconnect", "device"}] for Wi-Fi
        # The way back after a failed join (go_back), while it lasts. Only
        # the thread touches it (set_back); written to back_file as the
        # service stops, for the next one.
        self.back = None
        self.back_file = back_file

    # ── what goes out ──
    def wire(self):
        with self.lock:
            st = dict(self.st)
            st["networks"] = [dict(n) for n in st["networks"]]
            st["addresses"] = list(st["addresses"])
            st["job"] = dict(st["job"]) if st["job"] else None
            return st

    def set(self, **kw):
        with self.lock:
            self.st.update(kw)
        self.changed()

    def busy(self):
        """A job under way that another mustn't interrupt. One that's only
        following NetworkManager (the way back) isn't: a new one takes
        over."""
        j = self.st["job"]
        return bool(j and j.get("state") != "done" and not j.get("following"))

    def new_job(self, kind, ssid):
        """Under the lock."""
        self.job_n += 1
        self.st["job"] = {"n": self.job_n, "kind": kind, "ssid": ssid, "state": "starting", "result": None,
                          "error": None, "back_to": None, "following": False, "slow": False, "long": False,
                          "in_range": None, "instead": False}
        return self.job_n

    # ── asks, from the service's loop ──
    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self.work, name="network", daemon=True)
        self.thread.start()
        self.jobs.put(("start", {}))

    def stop(self):
        self.running = False
        self.jobs.put(None)
        if self.thread:
            self.thread.join(5)

    def refresh(self, why="asked"):
        if self.jobs.qsize() < 2:  # one waiting is enough: it reads everything
            self.jobs.put(("refresh", {"why": why}))

    def scan(self):
        """A fresh look at what's nearby, at most every SCAN_EVERY_S."""
        now = time.monotonic()
        if now - self.scan_asked < SCAN_EVERY_S:
            return False
        self.scan_asked = now
        self.jobs.put(("scan", {}))
        return True

    def join(self, ssid, password=None):
        """Starts a join: its progress and result are in wire()'s job.
        Returns (n, None), or (None, error) when it can't start."""
        if not ssid_ok(ssid):
            return None, "bad_ssid"
        if password is not None and not password_ok(password):
            return None, "bad_password"
        with self.lock:
            if self.busy():
                return None, "busy"
            n = self.new_job("join", ssid)
        self.changed()
        self.jobs.put(("join", {"n": n, "ssid": ssid, "password": password}))
        return n, None

    def forget(self, ssid):
        if not ssid_ok(ssid):
            return None, "bad_ssid"
        with self.lock:
            if self.busy():
                return None, "busy"
            n = self.new_job("forget", ssid)
        self.changed()
        self.jobs.put(("forget", {"n": n, "ssid": ssid}))
        return n, None

    # ── the thread ──
    def work(self):
        """The jobs, one at a time, and the way back's look at
        NetworkManager whenever it's due, between them."""
        while self.running:
            b = self.back
            try:
                item = self.jobs.get(timeout=max(0.0, b["next"] - time.monotonic()) if b else None)
            except queue.Empty:
                item = "tick"
            if item is None:
                break
            if item != "tick":
                self.run_job(*item)
            if self.back and time.monotonic() >= self.back["next"]:
                self.run_job("back", {})
        self.run_job("hand_over", {})

    def run_job(self, kind, kw):
        back = self.back
        try:
            getattr(self, "do_" + kind)(**kw)
        except Exception as e:  # noqa: BLE001 -- a bug in one job mustn't stop the next
            import traceback
            self.log("network_error", job=kind, error=repr(e), trace=traceback.format_exc()[-1500:])
            if kind in ("join", "forget"):
                self.job(kw.get("n"), state="done", result="failed", error="failed", following=False)
            if kind == "join" and back and self.back is None:
                # The way back it had taken over goes on: a join that broke
                # mustn't leave the console offline.
                self.set_back(dict(back, next=time.monotonic()))
                self.log("network_back_kept", ssid=back["ssid"], why="error")

    def job(self, n, **kw):
        with self.lock:
            j = self.st["job"]
            if j and j["n"] == n:
                j.update(kw)
        self.changed()

    def do_start(self):
        """At start: a trial connection a crash left behind is deleted, or
        kept as the network if it's up (not still connecting: a restart
        mid-join) and online; then the first read."""
        self.read_check()
        self.read("start")
        for p in [p for p in self.profiles if p["id"].startswith(TRIAL)]:
            state = self.active_state(p["uuid"])
            conn = self.wait_online() if state == "activated" else None
            if conn == "full":
                self.log("network_trial_kept", ssid=p["ssid"])
                self.keep(p["uuid"], p["ssid"])
            else:
                self.log("network_trial_cleared", ssid=p["ssid"], state=state, connectivity=conn)
                self.nm("con", "delete", "uuid", p["uuid"])
        self.read("trials")
        self.resume_back()

    def read_check(self):
        on = self.nm.check_available()
        if on != self.check_on:
            self.log("network_check", available=on, probe=PROBE_URL if on is False else None)
        self.check_on = on

    def active_state(self, uuid):
        """An active connection's state (activating, activated, ...), or None
        when it isn't active."""
        rows, _ = self.nm.rows("-t", "-f", "UUID,STATE", "con", "show", "--active")
        return next((r[1] for r in rows or [] if len(r) >= 2 and r[0] == uuid), None)

    def ssid_for(self, uuid):
        if uuid not in self.ssid_of:
            rc, ssid, _ = self.nm("-t", "-g", "802-11-wireless.ssid", "con", "show", "uuid", uuid)
            if rc != 0:
                return None
            self.ssid_of[uuid] = split(ssid.rstrip("\n"))[0] if ssid.strip() else ""
        return self.ssid_of[uuid] or None

    def do_refresh(self, why):
        if self.read(why) and why == "poll":
            self.retry_last_wifi()

    def retry_last_wifi(self):
        """On the minute poll, recover from a dropped link after NetworkManager
        has stopped trying. Its profile timestamps survive a service restart."""
        wifi = self.st["wifi"]
        if not wifi or wifi["state"] != "disconnected" or self.back or self.busy():
            return
        last = max((p for p in self.profiles if p["last_used"] and not p["id"].startswith(TRIAL)),
                   key=lambda p: p["last_used"], default=None)
        if not last or not last["autoconnect"] or not any(n["ssid"] == last["ssid"] for n in self.st["networks"]):
            return
        # Recheck the device just before activating: it may have started
        # joining on its own, or someone may have explicitly disconnected it.
        dev = wifi["device"]
        rc, out, _ = self.nm("-g", "GENERAL.STATE,GENERAL.REASON,GENERAL.AUTOCONNECT", "dev", "show", dev)
        fields = out.splitlines()
        if rc != 0 or len(fields) != 3 or not fields[0].startswith("30 ") or fields[2] != "yes":
            return
        if fields[1].startswith(("38 ", "39 ")):  # connection removed or user-requested disconnect
            return
        rc, _, _ = self.nm("-w", "0", "con", "up", "uuid", last["uuid"], "ifname", dev)
        self.log("network_reconnect", ssid=last["ssid"], requested=rc == 0)

    def do_scan(self):
        self.set(scanning=True)
        wifi = self.st["wifi"]
        if wifi:
            rc, _, err = self.nm("dev", "wifi", "rescan", "ifname", wifi["device"])
            if rc == 0:
                time.sleep(self.scan_wait)
            else:
                self.log("network_scan", ok=False, error=err[:200])  # too soon after the last: list what's there
        self.read("scan")
        with self.lock:
            self.st["scanning"] = False
            self.st["scanned"] = True
        self.changed()
        self.scanned()

    # ── reading ──
    def read(self, why):
        rows, err = self.nm.rows("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev")
        if rows is None:
            first = self.st["available"] is not False
            self.set(available=False, error=err, ethernet=None, wifi=None, networks=[], saved=[],
                     connectivity="unknown", addresses=self.addresses())
            if first:
                self.log("network", available=False, error=err, why=why)
            return False
        wifi = eth = None
        for r in rows:
            if len(r) < 4:
                continue
            dev, typ, state, conn = r[:4]
            if typ == "wifi" and wifi is None:
                wifi = {"device": dev, "state": state, "connection": conn or None}
            elif typ == "ethernet" and eth is None:
                eth = {"device": dev, "state": state, "connected": state.startswith("connected")}
        profiles = self.read_profiles()
        nets = self.read_networks(wifi["device"]) if wifi else []
        if why == "poll":
            self.read_check()  # NetworkManager's configuration may have been reloaded
        if wifi:
            up = next((p for p in profiles if p["device"] == wifi["device"]), None)
            here = next((n for n in nets if n["in_use"]), None)
            wifi.update(connected=wifi["state"].startswith("connected"), ssid=up["ssid"] if up else None,
                        uuid=up["uuid"] if up else None, signal=here["signal"] if here else None,
                        security=here["security"] if here else None)
            del wifi["connection"]
        # Ethernet shows only when it's plugged in.
        eth = eth if eth and eth["state"] not in ("unavailable", "unmanaged") else None
        conn = self.connectivity(check=False, what=((wifi or {}).get("uuid"), (wifi or {}).get("connected"),
                                                    bool(eth and eth["connected"])))
        saved = sorted({p["ssid"] for p in profiles if p["ssid"] and not p["id"].startswith(TRIAL)})
        for n in nets:
            n["saved"] = n["ssid"] in saved
        before = (self.st["wifi"] or {}).get("ssid"), self.st["connectivity"], bool(self.st["ethernet"])
        self.profiles = profiles
        self.set(available=True, error=None, wifi=wifi, ethernet=eth, networks=nets, saved=saved,
                 connectivity=conn, addresses=self.addresses())
        after = (wifi or {}).get("ssid"), conn, bool(eth)
        if before != after or why == "start":
            self.log("network", why=why, wifi=after[0], connectivity=conn, ethernet=after[2],
                     signal=(wifi or {}).get("signal"), networks=len(nets), saved=len(saved))
        return True

    def read_profiles(self):
        rows, _ = self.nm.rows("-t", "-f", "NAME,UUID,TYPE,AUTOCONNECT,DEVICE,TIMESTAMP", "con", "show")
        out = []
        for r in rows or []:
            if len(r) < 6 or r[2] not in WIFI_TYPES or r[1] in {p["uuid"] for p in out}:
                continue
            name, uuid, _, auto, dev = r[:5]
            if uuid not in self.ssid_of:
                rc, ssid, _ = self.nm("-t", "-g", "802-11-wireless.ssid", "con", "show", "uuid", uuid)
                if rc != 0:
                    continue
                self.ssid_of[uuid] = split(ssid.rstrip("\n"))[0] if ssid.strip() else ""
            out.append({"id": name, "uuid": uuid, "ssid": self.ssid_of[uuid], "autoconnect": auto == "yes",
                        "device": dev or None, "last_used": int(r[5]) if r[5].isdigit() else 0})
        return out

    def read_networks(self, device):
        rows, _ = self.nm.rows("-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan",
                               "no", "ifname", device)
        best = {}
        for r in rows or []:
            if len(r) < 4 or not r[1]:
                continue  # a hidden network: no name to show
            in_use, ssid, signal, security = r[:4]
            try:
                signal = max(0, min(100, int(signal)))
            except ValueError:
                signal = 0
            security = "" if security in ("", "--") else security
            n = best.get(ssid)
            if n is None or signal > n["signal"]:
                best[ssid] = {"ssid": ssid, "signal": signal, "security": security,
                              "secure": kind_of(security) != "open", "kind": kind_of(security),
                              "in_use": (n or {}).get("in_use", False)}
            if in_use.strip() == "*":
                best[ssid]["in_use"] = True
        return sorted(best.values(), key=lambda n: (-n["signal"], n["ssid"].lower()))

    def read_connectivity(self, check):
        """NetworkManager's connectivity; "unknown" when nmcli fails or
        doesn't answer, which is never taken as a yes."""
        args = ("networking", "connectivity") + (("check",) if check else ())
        rc, out, _ = self.nm(*args, timeout=CHECK_CALL_S if check else CALL_S)
        v = out.strip()
        return v if rc == 0 and v in CONNECTIVITY else "unknown"

    def connectivity(self, check, what=None):
        """NetworkManager's, unless it doesn't check (check_on False) and
        says full: then a probe of our own says. check: asked afresh (a
        join); else the last probe of the same network in use (what) is used
        for PROBE_EVERY_S."""
        c = self.read_connectivity(check)
        if self.check_on is not False or c != "full":
            return c
        now = time.monotonic()
        if not check and self.probed and self.probed[0] == what and now - self.probed[1] < PROBE_EVERY_S:
            return self.probed[2]
        v = self.probe_within(PROBE_S)
        if not self.probed or self.probed[2] != v or self.probed[0] != what:
            self.log("network_probe", connectivity=v, why="join" if check else "read")
        self.probed = (what, now, v)
        return v

    def probe_within(self, seconds):
        """The probe, given seconds at most: a name lookup can hang far
        longer on a network that drops what it's sent."""
        out = []
        t = threading.Thread(target=lambda: out.append(self.probe()), name="network-probe", daemon=True)
        t.start()
        t.join(seconds)
        return out[0] if out else "limited"

    def online(self):
        """Full connectivity, as NetworkManager last said."""
        return self.st["connectivity"] == "full"

    # ── joining and forgetting ──
    def do_join(self, n, ssid, password):
        """A way back under way (an earlier join's) goes on until this join
        gets as far as bringing a connection up: one that fails before
        (unsupported, no password, its connection not made) leaves it
        going, and the console isn't left offline for it."""
        back = self.back
        self.read_check()  # before the read, whose connectivity says whether it was online
        if not self.read("join"):
            return self.job(n, state="done", result="failed", error="no_network_manager")
        wifi = self.st["wifi"]
        if not wifi:
            return self.job(n, state="done", result="failed", error="no_wifi")
        dev = wifi["device"]
        old = {"uuid": wifi["uuid"], "ssid": wifi["ssid"]} if wifi.get("uuid") else None
        was_online = self.online()
        if back:
            # If this one fails too, it's the way back's network it goes
            # back to, whatever the device is doing right now.
            old, was_online = {"uuid": back["uuid"], "ssid": back["ssid"]}, back["was_online"]
        if wifi["connected"] and wifi["ssid"] == ssid and password is None:
            return self.job(n, state="done", result="joined", error=None)
        near = next((x for x in self.st["networks"] if x["ssid"] == ssid), None)
        kind = near["kind"] if near else ("psk" if password else "open")
        if kind == "unsupported":
            return self.job(n, state="done", result="failed", error="unsupported")
        saved = sorted((p for p in self.profiles if p["ssid"] == ssid and not p["id"].startswith(TRIAL)),
                       key=lambda p: (not p["autoconnect"], -p["last_used"]))
        trial = None
        ids = [p["uuid"] for p in saved]
        if password is None and saved:
            target = saved[0]["uuid"]
            if back and back["uuid"] in ids:
                # The network on its way back: followed, not started over
                # (go_back carries the way back on, its clock and tries kept).
                self.log("network_join", ssid=ssid, following=True, old=old["ssid"])
                self.job(n, state="connecting", following=True)
                return self.go_back(n, {"uuid": back["uuid"], "ssid": ssid}, dev, was_online, joining=True, was=back)
            if wifi.get("uuid") in ids and not wifi["connected"]:
                # NetworkManager's own autoconnect is bringing it up: that
                # attempt is followed, not started over, and if it ends
                # without the network the join tries itself (join_after).
                self.log("network_join", ssid=ssid, following=True, old=(back or {}).get("ssid"))
                self.end_back(back, "join")
                self.job(n, state="connecting", following=True)
                return self.go_back(n, {"uuid": wifi["uuid"], "ssid": ssid}, dev, was_online, joining=True,
                                    then={"target": target, "old": old if back else None})
        elif password is None and kind != "open":
            return self.job(n, state="done", result="failed", error="needs_password")
        else:
            trial, err = self.add_trial(dev, ssid, password, kind)
            if not trial:
                self.log("network_join", ssid=ssid, ok=False, step="add", error=err[:300])
                return self.job(n, state="done", result="failed", error="failed")
            target = trial
        self.end_back(back, "join")
        return self.connect(n, ssid, target, trial, bool(saved), old, was_online, dev, has_psk=password is not None)

    def connect(self, n, ssid, target, trial, saved, old, was_online, dev, has_psk=False):
        """A join's own try at target: kept if it works, else the trial
        goes and the way back to old starts."""
        self.job(n, state="connecting", following=False)
        t0 = time.monotonic()
        with self.nm.watch_states(dev) as watch:
            rc, _, err = self.nm("-w", JOIN_S, "con", "up", "uuid", target, timeout=JOIN_S + 15)
            states = watch.stop(wait_failed=rc != 0)
        error = None if rc == 0 else classify(rc, err, states=states, has_psk=has_psk)
        conn = None
        if rc == 0:
            self.job(n, state="checking")
            conn = self.wait_online()
            # Not confirmed (a check that failed or never answered) counts
            # as no internet when there was internet before.
            if conn != "full" and (conn != "unknown" or was_online):
                error = "portal" if conn == "portal" else "no_internet"
        self.log("network_join", ssid=ssid, ok=error is None, new=bool(trial), saved=saved,
                 took_s=round(time.monotonic() - t0, 1), rc=rc, error=error, connectivity=conn,
                 detail=(err or "")[:300] if rc else None, old=(old or {}).get("ssid"),
                 **({"states": [list(s) for s in states[-8:]]} if rc and states else {}))
        # Up, but no internet: kept if the console wasn't online before (it's
        # no worse off), else it goes back to what worked.
        keep = error is None or (rc == 0 and not (old and was_online))
        if keep:
            if trial:
                self.keep(trial, ssid)
            self.read("joined")
            return self.job(n, state="done", result="joined", error=error)
        if trial:
            self.nm("con", "delete", "uuid", trial)
        if old and old["uuid"] != target:
            # The heading can say it didn't work at once (error), while the
            # way back goes on.
            self.job(n, state="falling_back", back_to=old["ssid"], error=error, following=True)
            return self.go_back(n, old, dev, was_online, failed=None if trial else target)
        self.read("join_failed")
        return self.job(n, state="done", result="failed", error=error)

    def add_trial(self, dev, ssid, password, kind):
        """A connection of its own for the network, autoconnect off until
        it works: the one in use isn't touched.

        Note: nmcli con add has no --passwd-file or stdin secret flag (unlike
        nmcli con up / dev wifi connect, whose transient secret agent does not
        persist 802-11-wireless-security.psk in Settings.AddConnection), and
        the console image carries stdlib Python without python3-dbus, so
        wifi-sec.psk is passed via argv; games run inside isolated bwrap
        --unshare-pid namespaces and cannot read host /proc/<pid>/cmdline. Any
        echoed password in nmcli stderr is redacted before logging."""
        args = ["con", "add", "type", "wifi", "ifname", dev, "con-name", TRIAL + ssid, "ssid", ssid,
                "connection.autoconnect", "no"]
        if kind != "open":
            args += ["wifi-sec.key-mgmt", "sae" if kind == "sae" else "wpa-psk", "wifi-sec.psk", password]
        rc, out, err = self.nm(*args)
        if rc != 0:
            if password and err:
                err = err.replace(password, "<redacted>")
            return None, err
        rows, _ = self.nm.rows("-t", "-f", "NAME,UUID", "con", "show")
        uuid = next((r[1] for r in rows or [] if len(r) >= 2 and r[0] == TRIAL + ssid), None)
        return uuid, None if uuid else "the new connection isn't listed"

    def keep(self, uuid, ssid):
        """The trial worked: autoconnect on, any superseded saved profiles
        for the same SSID removed, and named as the network (falling back
        to "<ssid> 2", ... only if another connection still holds that name)."""
        rc, _, err = self.nm("con", "modify", "uuid", uuid, "connection.autoconnect", "yes")
        if rc != 0:
            self.log("network_keep", ssid=ssid, ok=False, error=err[:300])
            return
        removed = set()
        for p in self.profiles:
            if p["uuid"] != uuid and p["ssid"] == ssid and not p["id"].startswith(TRIAL):
                drc, _, derr = self.nm("con", "delete", "uuid", p["uuid"])
                if drc == 0:
                    removed.add(p["uuid"])
                else:
                    self.log("network_keep_prune", ssid=ssid, old_id=p["id"], ok=False, error=derr[:300])
        taken = {p["id"] for p in self.profiles if p["uuid"] != uuid and p["uuid"] not in removed}
        name, i = ssid, 2
        while name in taken:
            name, i = f"{ssid} {i}", i + 1
        rc, _, err = self.nm("con", "modify", "uuid", uuid, "connection.id", name)
        if rc != 0:
            self.log("network_keep", ssid=ssid, ok=False, error=err[:300])

    # ── the way back (the module's docstring) ──
    def go_back(self, n, net, dev, was_online, failed=None, joining=False, was=None, then=None):
        """Job n follows net ({"uuid", "ssid"}) until it's up on dev. failed:
        the saved connection a join asked for, which NetworkManager may still
        be activating after nmcli's wait ran out (taken down for net at
        once). joining: the job is a join of net itself. was: the way back
        this one carries on (same network), its clock and tries kept. then:
        a join following NetworkManager's own attempt, only that one
        ({"target", "old"}: join_after). n is None for a way back taken up
        again at start, which no job of this service's is following."""
        now = time.monotonic()
        same = was and was["uuid"] == net["uuid"]
        self.set_back({"n": n, "uuid": net["uuid"], "ssid": net["ssid"], "dev": dev, "was_online": was_online,
                       "failed": failed, "joining": joining, "since": was["since"] if same else now,
                       "quiet": was["quiet"] if same else now, "ups": was["ups"] if same else 0,
                       "seen": None, "said": None, "next": now, "then": then})
        self.log("network_back", ssid=net["ssid"], n=n, joining=joining, once=bool(then),
                 waited_s=self.waited(self.back))

    def set_back(self, b):
        """The way back, and its network's name in the state (back), which
        shows it whichever job is the state's now."""
        self.back = b
        with self.lock:
            self.st["back"] = b["ssid"] if b and not b.get("then") else None
        self.changed()

    def end_back(self, b, why):
        """A way back, taken over."""
        if b:
            if self.back is b:
                self.set_back(None)
            self.log("network_back_ended", ssid=b["ssid"], why=why, waited_s=self.waited(b))

    @staticmethod
    def waited(b):
        return round(time.monotonic() - b["since"], 1)

    def do_back(self):
        """One look at NetworkManager, and what follows from it."""
        b = self.back
        if not b:
            return
        now = time.monotonic()
        b["next"] = now + BACK_TICK_S[1 if now - b["since"] >= BACK_LONG_S else 0]
        rows, err = self.nm.rows("-t", "-f", "UUID,STATE,DEVICE", "con", "show", "--active")
        if rows is None:
            if b["seen"] != ("nmcli", err):
                b["seen"] = ("nmcli", err)
                self.log("network_back_seen", ssid=b["ssid"], error=(err or "")[:200], waited_s=self.waited(b))
            return self.back_words(b)  # NetworkManager isn't answering: looked at again next time
        mine = next((r[1] for r in rows if len(r) >= 3 and r[0] == b["uuid"]), None)
        other = next((r for r in rows if len(r) >= 3 and r[2] == b["dev"] and r[0] != b["uuid"]), None)
        if (mine, other and other[:2]) != b["seen"]:
            b["seen"] = (mine, other and other[:2])
            self.log("network_back_seen", ssid=b["ssid"], state=mine or "none", other=other[:2] if other else None,
                     waited_s=self.waited(b))
        if mine == "activated":
            return self.back_over(b, "fell_back", b["ssid"])
        if other and other[0] != b["failed"]:
            if other[1] == "activated":
                # NetworkManager chose another saved network: online, not
                # cut off. Another connection for the same name (Enter
                # password on the one in use keeps the trial as "X 2") is
                # the same network to the household: it's back.
                ssid = self.ssid_for(other[0])
                return self.back_over(b, "fell_back", ssid or b["ssid"], instead=ssid != b["ssid"])
            b["quiet"] = now  # it's activating another: not interrupted
        elif mine:
            b["quiet"] = now  # NetworkManager is at it (activating): left to it
        else:
            # Nothing under way for it: NetworkManager's attempt ended, or
            # its autoconnect didn't start or is blocked. A join's own
            # network still activating (failed) is replaced at once.
            gap = 0 if other else BACK_AGAIN_S[min(b["ups"], len(BACK_AGAIN_S) - 1)]
            if now - b["quiet"] >= gap:
                if b["then"]:
                    return self.join_after(b)
                rc, _, err = self.nm("-w", "0", "con", "up", "uuid", b["uuid"])
                b["ups"] += 1
                b["quiet"] = time.monotonic()
                self.log("network_fallback", ssid=b["ssid"], up=b["ups"], ok=rc == 0, waited_s=self.waited(b),
                         detail=(err or "")[:300] if rc else None)
                if rc == 10:  # no such connection: forgotten meanwhile, by something else
                    return self.back_over(b, "fallback_failed", b["ssid"])
        self.back_words(b)

    def back_words(self, b):
        """slow, long and in_range, for the launcher's words, when they
        change."""
        waited = time.monotonic() - b["since"]
        words = (waited >= BACK_SLOW_S, waited >= BACK_LONG_S,
                 any(x["ssid"] == b["ssid"] for x in self.st["networks"]))
        if words != b["said"]:
            if b["said"] is None or words[:2] != b["said"][:2]:
                self.log("network_back_slow", ssid=b["ssid"], slow=words[0], long=words[1], in_range=words[2],
                         waited_s=round(waited, 1), ups=b["ups"])
            b["said"] = words
            self.job(b["n"], slow=words[0], long=words[1], in_range=words[2])

    def join_after(self, b):
        """A join that followed NetworkManager's own attempt, which ended
        without the network: the join's own try now, as any join's, which
        says why if it fails (a saved password that's wrong now: "Enter
        password", not trying it every minute for ever)."""
        self.set_back(None)
        t = b["then"]
        self.log("network_join_after", ssid=b["ssid"], waited_s=self.waited(b))
        try:
            return self.connect(b["n"], b["ssid"], t["target"], None, True, t["old"], b["was_online"], b["dev"])
        except Exception:
            self.job(b["n"], state="done", result="failed", error="failed", following=False)
            if t["old"] and not self.back:
                self.go_back(None, t["old"], b["dev"], b["was_online"])  # its way back goes on
            raise

    def back_over(self, b, result, ssid, instead=False):
        self.set_back(None)
        self.log("network_came_back" if result == "fell_back" else "network_back_gone", ssid=ssid,
                 waited_s=self.waited(b), ups=b["ups"], instead=instead, joining=b["joining"])
        self.read("came_back")
        if b["joining"]:
            # A join of the network on its way back: joined, or (rarely) not.
            if result == "fell_back" and not instead:
                return self.job(b["n"], state="done", result="joined", error=None, following=False)
            if result == "fallback_failed":
                return self.job(b["n"], state="done", result="failed", error="failed", following=False)
            return self.job(b["n"], state="done", result="fell_back", error="failed", back_to=ssid, instead=True,
                            following=False)
        self.job(b["n"], state="done", result=result, back_to=ssid, instead=instead, following=False)

    def do_hand_over(self):
        """The service stopping mid-way back: NetworkManager is left
        activating the old network, so its autoconnect being blocked
        doesn't leave the console off once we're gone, unless it's at
        another network (as do_back leaves it). And the way back is
        written down, for the service started again (resume_back). A join
        following NetworkManager's own attempt hands over its own way back,
        if it had one."""
        b = self.back
        if not b:
            return
        self.set_back(None)
        net = b["then"]["old"] if b["then"] else {"uuid": b["uuid"], "ssid": b["ssid"]}
        if not net:
            return
        rows, _ = self.nm.rows("-t", "-f", "UUID,STATE,DEVICE", "con", "show", "--active")
        state = next((r[1] for r in rows or [] if len(r) >= 3 and r[0] == net["uuid"]), None)
        other = next((r for r in rows or [] if len(r) >= 3 and r[2] == b["dev"] and r[0] != net["uuid"]), None)
        busy = bool(other) and (other[1] == "activated" or other[0] != b["failed"])
        rc = None
        if state is None and not busy:
            rc, _, _ = self.nm("-w", "0", "con", "up", "uuid", net["uuid"])
        kept = state != "activated" and not (other and other[1] == "activated")
        if kept:
            self.write_back({"uuid": net["uuid"], "ssid": net["ssid"], "was_online": b["was_online"]})
        self.log("network_back_ended", ssid=net["ssid"], why="stopping", state=state, other=other[:2] if other
                 else None, up=rc == 0 if rc is not None else None, kept=kept, waited_s=self.waited(b))

    def write_back(self, rec):
        if not self.back_file:
            return
        tmp = self.back_file + ".new"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(rec, f)
            os.replace(tmp, self.back_file)
        except OSError as e:
            self.log("network_back_file", ok=False, error=str(e))

    def resume_back(self):
        """At start: a way back the service was on when it stopped (a
        deploy, a crash), carried on while the Wi-Fi is down and its
        connection is still saved."""
        if not self.back_file:
            return
        try:
            fd = os.open(self.back_file, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd) as f:
                text = f.read()
            os.remove(self.back_file)
        except FileNotFoundError:
            return
        except OSError as e:
            self.log("network_back_file", ok=False, error=str(e))
            return
        try:
            rec = json.loads(text)
        except ValueError:
            rec = None
        rec = rec if isinstance(rec, dict) and isinstance(rec.get("ssid"), str) else {}
        wifi = self.st["wifi"]
        ok = any(p["uuid"] == rec.get("uuid") for p in self.profiles)
        if not ok or not wifi or wifi["connected"]:
            self.log("network_back_resumed", ssid=rec.get("ssid"), ok=False, saved=ok,
                     connected=bool(wifi and wifi["connected"]))
            return
        self.log("network_back_resumed", ssid=rec["ssid"], ok=True)
        self.go_back(None, {"uuid": rec["uuid"], "ssid": rec["ssid"]}, wifi["device"], rec.get("was_online") is True)

    def wait_online(self):
        """The connectivity check, asked until it says full (DHCP and the
        check take a moment), for up to CHECK_S: NetworkManager's, or our
        probe where it has none. What it last said for sure, else unknown:
        a check that failed or timed out isn't an answer."""
        deadline = time.monotonic() + CHECK_S
        last = "unknown"
        while True:
            c = self.connectivity(check=True)
            if c != "unknown":
                last = c
            if c == "full" or time.monotonic() >= deadline:
                return last
            time.sleep(1.0)

    def do_forget(self, n, ssid):
        b = self.back
        if b and b["ssid"] == ssid:
            self.end_back(b, "forgotten")  # nothing to go back to
        self.read("forget")
        ps = [p for p in self.profiles if p["ssid"] == ssid]
        self.job(n, state="forgetting")
        ok = True
        for p in ps:
            rc, _, err = self.nm("con", "delete", "uuid", p["uuid"])
            ok = ok and rc == 0
            if rc != 0:
                self.log("network_forget", ssid=ssid, ok=False, error=err[:300])
        self.log("network_forget", ssid=ssid, ok=ok, connections=len(ps))
        self.read("forgot")
        self.job(n, state="done", result="forgotten" if ok and ps else "failed",
                 error=None if ok and ps else "failed")
