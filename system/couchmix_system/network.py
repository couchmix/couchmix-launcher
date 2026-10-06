"""Wi-Fi and Ethernet, through NetworkManager's nmcli (milestone 018).

The launcher only draws; this joins, forgets and reads. nmcli talks to
NetworkManager over D-Bus, so this needs no library beyond Python's own,
and it's allowed to as the console's user: polkit lets the user of the
active local session change system connections (Debian's rule for the sudo
and netdev groups) and control the network, and spike/pi/setup.sh installs
a rule that lets the console's user do the same from its user services
whatever the session (50-couchmix-network.rules).

What it reads, each time something changes (nmcli monitor, the service's
loop) and every minute: the devices (the first Wi-Fi and the first
Ethernet), the saved connections and which is up, NetworkManager's
connectivity (full, limited, portal, none, unknown), and the networks
nearby from its last scan, one per name, strongest first. A scan is asked
for only while someone's looking (the launcher's Network screen).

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
  - It worked: autoconnect on, named as the network, so it's there after a
    reboot (NetworkManager saves it; on the Pi, as a netplan file). The
    connections that were there stay as they were.
  - It failed: the trial connection is deleted and the network that was in
    use comes back: NetworkManager's own autoconnect is waited for (a
    con up over it would start it again), and only if it doesn't, it's
    brought up. The result says so. A trial left by a crash is cleared at
    the next start, unless it's up and online: then it's kept.
  - Forgetting deletes every saved connection for that name.

Errors are a word the launcher turns into a sentence: wrong_password,
out_of_range, no_internet, portal, needs_password, unsupported (WEP and
802.1X networks), no_wifi, failed.

The slow work (a join takes seconds, nmcli itself 20-50 ms a call on the
Pi) runs on a thread of its own, one job at a time; the service's loop is
told (changed) when there's something new to publish. Passwords are never
logged; nmcli is given one on its command line for a moment, as
`nmcli dev wifi connect` is.
"""

import http.client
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
BACK_WAIT_S = 20.0  # after a failed join, NetworkManager's autoconnect of the old network, waited for this long
BACK_START_S = 3.0  # ... once it has started; if it hasn't by then, it's brought up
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
ETHERNET_TYPES = ("802-3-ethernet", "ethernet")
CONNECTIVITY = ("full", "limited", "portal", "none", "unknown")
SSID_MAX = 32  # bytes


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


def classify(rc, err):
    """Why a connection didn't come up, from nmcli's exit code and words
    (it says NetworkManager's reason with its number: "(7) Secrets were
    required, but not provided")."""
    e = err or ""
    if rc == 10 or "No network with SSID" in e or "(53)" in e or "could not be found" in e:
        return "out_of_range"
    if "(7)" in e or "Secrets were required" in e or "(8)" in e or "supplicant" in e.lower():
        return "wrong_password"
    if "(5)" in e or "IP configuration" in e:
        return "no_internet"
    if rc == 3 or "Timeout" in e:
        return "out_of_range"
    return "failed"


class Nmcli:
    """nmcli, run with English words (its errors are read) and a timeout.
    run is subprocess.run or a test's stand-in. Calls return (returncode,
    stdout, stderr); returncode None when there's no nmcli at all."""

    def __init__(self, path="nmcli", run=subprocess.run, dbus_send="dbus-send"):
        self.path, self.run, self.dbus_send = path, run, dbus_send
        self.env = {**os.environ, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}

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

    def __init__(self, nmcli, log, changed=lambda: None, scan_wait=SCAN_WAIT_S, probe=probe):
        self.nm = nmcli
        self.log = log
        self.changed = changed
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
                   "networks": [], "saved": [], "scanning": False, "scanned": False, "job": None}
        self.profiles = []  # [{"id", "uuid", "ssid", "autoconnect", "device"}] for Wi-Fi

    # ── what goes out ──
    def wire(self):
        with self.lock:
            st = dict(self.st)
            st["networks"] = [dict(n) for n in st["networks"]]
            st["job"] = dict(st["job"]) if st["job"] else None
            return st

    def set(self, **kw):
        with self.lock:
            self.st.update(kw)
        self.changed()

    def busy(self):
        j = self.st["job"]
        return bool(j and j.get("state") != "done")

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
            self.job_n += 1
            n = self.job_n
            self.st["job"] = {"n": n, "kind": "join", "ssid": ssid, "state": "starting", "result": None,
                              "error": None, "back_to": None}
        self.changed()
        self.jobs.put(("join", {"n": n, "ssid": ssid, "password": password}))
        return n, None

    def forget(self, ssid):
        if not ssid_ok(ssid):
            return None, "bad_ssid"
        with self.lock:
            if self.busy():
                return None, "busy"
            self.job_n += 1
            n = self.job_n
            self.st["job"] = {"n": n, "kind": "forget", "ssid": ssid, "state": "starting", "result": None,
                              "error": None, "back_to": None}
        self.changed()
        self.jobs.put(("forget", {"n": n, "ssid": ssid}))
        return n, None

    # ── the thread ──
    def work(self):
        while self.running:
            item = self.jobs.get()
            if item is None:
                return
            kind, kw = item
            try:
                getattr(self, "do_" + kind)(**kw)
            except Exception as e:  # noqa: BLE001 -- a bug in one job mustn't stop the next
                import traceback
                self.log("network_error", job=kind, error=repr(e), trace=traceback.format_exc()[-1500:])
                if kind in ("join", "forget"):
                    self.job(kw.get("n"), state="done", result="failed", error="failed")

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

    def do_refresh(self, why):
        self.read(why)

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

    # ── reading ──
    def read(self, why):
        rows, err = self.nm.rows("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev")
        if rows is None:
            first = self.st["available"] is not False
            self.set(available=False, error=err, ethernet=None, wifi=None, networks=[], saved=[],
                     connectivity="unknown")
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
                        security=here["security"] if here else None,
                        enabled=wifi["state"] not in ("unavailable", "unmanaged"))
            del wifi["connection"]
        # Ethernet shows only when it's plugged in (milestone 018).
        eth = eth if eth and eth["state"] not in ("unavailable", "unmanaged") else None
        conn = self.connectivity(check=False, what=((wifi or {}).get("uuid"), (wifi or {}).get("connected"),
                                                    bool(eth and eth["connected"])))
        saved = sorted({p["ssid"] for p in profiles if p["ssid"] and not p["id"].startswith(TRIAL)})
        for n in nets:
            n["saved"] = n["ssid"] in saved
        before = (self.st["wifi"] or {}).get("ssid"), self.st["connectivity"], bool(self.st["ethernet"])
        self.profiles = profiles
        self.set(available=True, error=None, wifi=wifi, ethernet=eth, networks=nets, saved=saved,
                 connectivity=conn)
        after = (wifi or {}).get("ssid"), conn, bool(eth)
        if before != after or why == "start":
            self.log("network", why=why, wifi=after[0], connectivity=conn, ethernet=after[2],
                     signal=(wifi or {}).get("signal"), networks=len(nets), saved=len(saved))
        return True

    def read_profiles(self):
        rows, _ = self.nm.rows("-t", "-f", "NAME,UUID,TYPE,AUTOCONNECT,DEVICE", "con", "show")
        out = []
        for r in rows or []:
            if len(r) < 5 or r[2] not in WIFI_TYPES or r[1] in {p["uuid"] for p in out}:
                continue
            name, uuid, _, auto, dev = r[:5]
            if uuid not in self.ssid_of:
                rc, ssid, _ = self.nm("-t", "-g", "802-11-wireless.ssid", "con", "show", "uuid", uuid)
                if rc != 0:
                    continue
                self.ssid_of[uuid] = split(ssid.rstrip("\n"))[0] if ssid.strip() else ""
            out.append({"id": name, "uuid": uuid, "ssid": self.ssid_of[uuid], "autoconnect": auto == "yes",
                        "device": dev or None})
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
        self.read_check()  # before the read, whose connectivity says whether it was online
        if not self.read("join"):
            return self.job(n, state="done", result="failed", error="no_network_manager")
        wifi = self.st["wifi"]
        if not wifi:
            return self.job(n, state="done", result="failed", error="no_wifi")
        dev = wifi["device"]
        old = {"uuid": wifi["uuid"], "ssid": wifi["ssid"]} if wifi.get("uuid") else None
        was_online = self.online()
        if old and old["ssid"] == ssid and password is None and wifi["connected"]:
            return self.job(n, state="done", result="joined", error=None)
        near = next((x for x in self.st["networks"] if x["ssid"] == ssid), None)
        kind = near["kind"] if near else ("psk" if password else "open")
        if kind == "unsupported":
            return self.job(n, state="done", result="failed", error="unsupported")
        saved = [p for p in self.profiles if p["ssid"] == ssid and not p["id"].startswith(TRIAL)]
        trial = None
        if password is None and saved:
            target = saved[0]["uuid"]
        elif password is None and kind != "open":
            return self.job(n, state="done", result="failed", error="needs_password")
        else:
            trial, err = self.add_trial(dev, ssid, password, kind)
            if not trial:
                self.log("network_join", ssid=ssid, ok=False, step="add", error=err[:300])
                return self.job(n, state="done", result="failed", error="failed")
            target = trial
        self.job(n, state="connecting")
        t0 = time.monotonic()
        rc, _, err = self.nm("-w", JOIN_S, "con", "up", "uuid", target, timeout=JOIN_S + 15)
        error = None if rc == 0 else classify(rc, err)
        conn = None
        if rc == 0:
            self.job(n, state="checking")
            conn = self.wait_online()
            # Not confirmed (a check that failed or never answered) counts
            # as no internet when there was internet before.
            if conn != "full" and (conn != "unknown" or was_online):
                error = "portal" if conn == "portal" else "no_internet"
        self.log("network_join", ssid=ssid, ok=error is None, new=bool(trial), saved=bool(saved),
                 took_s=round(time.monotonic() - t0, 1), rc=rc, error=error, connectivity=conn,
                 detail=(err or "")[:300] if rc else None, old=(old or {}).get("ssid"))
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
        back = None
        if old and old["uuid"] != target:
            self.job(n, state="falling_back", back_to=old["ssid"])
            # NetworkManager goes back to it by itself (it's autoconnect),
            # and a con up while it's on its way would start it over.
            if self.came_back(old["uuid"]):
                back, rc2, err2 = True, 0, ""
            else:
                rc2, _, err2 = self.nm("-w", JOIN_S, "con", "up", "uuid", old["uuid"],
                                       timeout=JOIN_S + 15)
                back = rc2 == 0
            self.log("network_fallback", ssid=old["ssid"], ok=back, detail=(err2 or "")[:300] if rc2 else None)
        self.read("join_failed")
        if back is None:
            return self.job(n, state="done", result="failed", error=error)
        return self.job(n, state="done", result="fell_back" if back else "fallback_failed", error=error,
                        back_to=old["ssid"])

    def add_trial(self, dev, ssid, password, kind):
        """A connection of its own for the network, autoconnect off until
        it works: the one in use isn't touched."""
        args = ["con", "add", "type", "wifi", "ifname", dev, "con-name", TRIAL + ssid, "ssid", ssid,
                "connection.autoconnect", "no"]
        if kind != "open":
            args += ["wifi-sec.key-mgmt", "sae" if kind == "sae" else "wpa-psk", "wifi-sec.psk", password]
        rc, out, err = self.nm(*args)
        if rc != 0:
            return None, err
        rows, _ = self.nm.rows("-t", "-f", "NAME,UUID", "con", "show")
        uuid = next((r[1] for r in rows or [] if len(r) >= 2 and r[0] == TRIAL + ssid), None)
        return uuid, None if uuid else "the new connection isn't listed"

    def keep(self, uuid, ssid):
        """The trial worked: named as the network (unless another
        connection has that name), and autoconnect on, so it's used again
        after a reboot."""
        taken = {p["id"] for p in self.profiles if p["uuid"] != uuid}
        name, i = ssid, 2
        while name in taken:
            name, i = f"{ssid} {i}", i + 1
        rc, _, err = self.nm("con", "modify", "uuid", uuid, "connection.id", name, "connection.autoconnect", "yes")
        if rc != 0:
            self.log("network_keep", ssid=ssid, ok=False, error=err[:300])

    def came_back(self, uuid):
        """After a failed join: NetworkManager's autoconnect bringing the old
        network back, waited for. It starts within BACK_START_S or it's
        taken as not coming; once started, it has BACK_WAIT_S."""
        t0 = time.monotonic()
        while True:
            state = self.active_state(uuid)
            waited = time.monotonic() - t0
            if state == "activated":
                self.log("network_came_back", waited_s=round(waited, 1))
                return True
            if waited >= BACK_WAIT_S or (state is None and waited >= BACK_START_S):
                return False
            time.sleep(0.5)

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
