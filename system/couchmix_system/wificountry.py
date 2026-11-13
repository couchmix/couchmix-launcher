"""The Wi-Fi country (milestone 020).

Raspberry Pi OS keeps Wi-Fi blocked until a regulatory country is set
(raspberrypi-sys-mods' rfkill default_state=0: every radio starts blocked,
and systemd-rfkill unblocks only what it saved unblocked; a fresh image has
nothing saved for the Wi-Fi). A console made from the Couchmix image has no
country and no network, so there's nothing to look the country up with.
The access points nearby say it: their beacons carry a Country element
(802.11d, element 7), which `iw` prints as "Country: US".

What it does:
  - At start, whether a country is set: the boot partition's cmdline.txt
    (cfg80211.ieee80211_regdom=, where Raspberry Pi OS keeps it), else the
    kernel's own (`iw reg get`, its global domain). Without `iw` or a Wi-Fi
    device there's nothing to do (unknown), and the launcher doesn't wait.
  - None set: finding. The root helper unblocks Wi-Fi in the world
    domain (00, the most restrictive, which is legal everywhere: the
    kernel's domain anyway while none is set), NetworkManager is asked to
    scan (the console's user may: setup.sh's polkit rule), and the scan's
    results are read from the kernel (`iw dev wlan0 scan dump`, which
    needs no privilege and doesn't scan again). The country most access
    points announce wins, the strongest one's among a tie. Up to
    FIND_SCANS scans; the helper sets it (announced). If the helper can't
    run (not installed, polkit says no), Wi-Fi stays blocked and nothing
    can be set: failed, said rather than asked.
  - None announced: pick. The setup's Wi-Fi step asks (the launcher's
    country list, from {"cmd": "wifi_country"}); {"cmd": "wifi_country",
    "set": "XX"} has the helper set it (picked). Every scan after that
    (the launcher's, while its Wi-Fi list is up) is looked at again, and
    an announced country is taken as soon as one is heard.
  - A console that moves takes the new country the same way, but only
    while it's offline (no Wi-Fi connection, no Ethernet) with none of
    its saved networks nearby, and when at least MOVED_MIN_APS access
    points announce the new country and they're most of those that
    announce one (moved). A console that's online is never touched, so
    this can't cost it its connection.
  - Not in Settings (decided 2026-10-07).

The root helper is /usr/local/libexec/couchmix-wifi-country
(system/root/), started as couchmix-wifi-country@<XX|world>.service, a
oneshot system unit that polkit lets the console's user start, and
nothing else (system/root/install.sh). It does what raspi-config's
do_wifi_country does, no more.

The work is slow (seconds of scanning), so it runs on a thread of its own,
one job at a time; changed() tells the service's loop.
"""

import os
import queue
import re
import subprocess
import threading
import time
import unicodedata

ISO3166 = "/usr/share/zoneinfo/iso3166.tab"  # tzdata's: what raspi-config checks a country against
REGDB = "/lib/firmware/regulatory.db"  # wireless-regdb's: the countries the kernel knows
BOOT_CMDLINE = "/boot/firmware/cmdline.txt"
ARMBIAN_ENV = "/boot/armbianEnv.txt"
EXTLINUX_CONF = "/boot/extlinux/extlinux.conf"
PROC_CMDLINE = "/proc/cmdline"
# By its path: /usr/sbin isn't on a user's PATH on Debian, and this runs as
# the console's user.
IW = "/usr/sbin/iw"
UNIT = "couchmix-wifi-country@{}.service"
WORLD = "00"
FIRST = "US"  # the picker's first country
NAMES = {"GB": "United Kingdom"}  # tzdata says "Britain (UK)": not where anyone looks for it
FIND_SCANS = 4  # scans while finding, before asking
SCAN_WAIT_S = 5.0  # a scan in the world domain listens on each 5 GHz channel: it takes a few seconds
HELPER_S = 60.0  # systemctl start of the helper's oneshot
CALL_S = 10.0
MOVED_MIN_APS = 2  # routers (router())
DEVICE_TRIES = 4  # no Wi-Fi device at start: looked for this many times,
DEVICE_WAIT_S = 5.0  # this far apart
FAILED_AGAIN_S = 300.0  # after the helper failed, an announced country is tried again this long after
FIND_AGAIN_S = 30.0  # the world helper again, after it failed for a passing reason
FOR_GOOD = ("no_helper", "denied", "no_systemctl")  # failures trying again won't mend
CODE = re.compile(r"[A-Z]{2}")
REGDOM_ARG = re.compile(r"(?:^|\s)cfg80211\.ieee80211_regdom=(\S*)")


def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def iso3166(text):
    """{code: name} from tzdata's iso3166.tab."""
    out = {}
    for line in (text or "").splitlines():
        if line.startswith("#") or "\t" not in line:
            continue
        code, name = line.split("\t", 1)
        if CODE.fullmatch(code) and name.strip():
            out[code] = name.strip()
    return out


def regdb_countries(data):
    """The countries in wireless-regdb's regulatory.db: after its magic and
    version, 4-byte entries (alpha2, a pointer) up to a zero one. None if it
    isn't one."""
    if not data or len(data) < 12 or data[:4] != b"RGDB":
        return None
    out, o = set(), 8
    while o + 4 <= len(data):
        a = data[o:o + 2]
        if a == b"\0\0":
            return out
        out.add(a.decode("ascii", "replace"))
        o += 4
    return None


def countries(iso_path=ISO3166, regdb_path=REGDB):
    """{code: name}: tzdata's countries, those the regulatory database has
    too when it can be read (raspi-config lists the same), with a name
    people look for."""
    known = iso3166(read_text(iso_path))
    try:
        with open(regdb_path, "rb") as f:
            db = regdb_countries(f.read(1 << 20))
    except OSError:
        db = None
    if db:
        known = {c: n for c, n in known.items() if c in db}
    return {c: NAMES.get(c, n) for c, n in known.items()}


def sort_key(name):
    """By name as people read it: Åland under A, Côte d'Ivoire under C."""
    plain = unicodedata.normalize("NFKD", name)
    return "".join(ch for ch in plain if not unicodedata.combining(ch)).casefold()


def picker_order(known):
    """[(code, name)]: the United States first, then the rest by name."""
    rest = sorted(((c, n) for c, n in known.items() if c != FIRST), key=lambda cn: sort_key(cn[1]))
    return ([(FIRST, known[FIRST])] if FIRST in known else []) + rest


def cmdline_regdom(text):
    """cfg80211.ieee80211_regdom= on a kernel command line, or None."""
    m = None
    for m in REGDOM_ARG.finditer(text or ""):
        pass  # the last one counts, as the kernel takes it
    val = m.group(1) if m else None
    return val if val and val != WORLD else None


def armbian_regdom(text):
    """cfg80211.ieee80211_regdom= on extraargs= in /boot/armbianEnv.txt, or None."""
    code = None
    for m in re.finditer(r"(?m)^\s*extraargs=(.*)$", text or ""):
        code = cmdline_regdom(m.group(1))
    return code


def extlinux_regdom(text):
    """cfg80211.ieee80211_regdom= on append lines in extlinux.conf, or None."""
    code = None
    for m in re.finditer(r"(?im)^\s*append\s+(.*)$", text or ""):
        vals = REGDOM_ARG.findall(m.group(1))
        if vals:
            code = vals[-1] if vals[-1] and vals[-1] != WORLD else None
    return code


def boot_regdom(boot_cmdline=BOOT_CMDLINE, armbian_env=None, extlinux_conf=None, proc_cmdline=None):
    """The regdom persisted in the active boot config (cmdline.txt, armbianEnv.txt,
    or extlinux.conf), falling back to /proc/cmdline only when no boot config
    file exists."""
    for path in (boot_cmdline, armbian_env, extlinux_conf):
        if not path:
            continue
        text = read_text(path)
        if text is None:
            continue
        base = os.path.basename(path)
        if base == "armbianEnv.txt":
            return armbian_regdom(text)
        if base == "extlinux.conf":
            return extlinux_regdom(text)
        return cmdline_regdom(text)
    return cmdline_regdom(read_text(proc_cmdline)) if proc_cmdline else None


def reg_get_country(text):
    """The global domain's country from `iw reg get`: "00" while none is set.
    The per-wiphy sections after it (brcmfmac's "phy#0 country 99") aren't
    the global one."""
    section = None
    for line in (text or "").splitlines():
        if line == "global":
            section = "global"
        elif line.startswith("phy#"):
            section = "phy"
        elif section == "global":
            m = re.match(r"country (\S+):", line)
            if m:
                return m.group(1)
    return None


def first_interface(text):
    """The first Wi-Fi interface `iw dev` lists."""
    m = re.search(r"^\s*Interface (\S+)$", text or "", re.M)
    return m.group(1) if m else None


def parse_scan(text):
    """The access points in `iw dev X scan dump` (or `scan`): [{"bssid",
    "ssid", "signal" (dBm), "freq", "country" (the Country element's two
    characters, as sent: checked by tally), "associated"}]. iw prints
    the element's alpha2 as raw bytes; a beacon is anyone's to send."""
    out, cur = [], None
    for line in (text or "").splitlines():
        m = re.match(r"^BSS ([0-9a-fA-F:]{17})", line)
        if m:
            cur = {"bssid": m.group(1).lower(), "ssid": None, "signal": None, "freq": None, "country": None,
                   "associated": "-- associated" in line}
            out.append(cur)
            continue
        if cur is None or not line.startswith("\t") or line.startswith("\t\t"):
            continue
        field, _, value = line[1:].partition(": ")
        if field == "signal" and cur["signal"] is None:
            try:
                cur["signal"] = float(value.split()[0])
            except (ValueError, IndexError):
                pass
        elif field == "freq" and cur["freq"] is None:
            try:
                cur["freq"] = float(value.split()[0])
            except (ValueError, IndexError):
                pass
        elif field == "SSID" and cur["ssid"] is None:
            cur["ssid"] = value
        elif field == "Country" and cur["country"] is None:
            cur["country"] = value[:2]
    return out


def router(bssid):
    """The router a BSSID is likely one network of: the same but for the
    first octet (a locally administered address, for a guest network, sets
    bits there) and the last octet's lowest three bits (a radio's next
    networks, the other band's). A heuristic: vendors differ."""
    o = bssid.lower().split(":")
    if len(o) != 6:
        return bssid
    try:
        last = int(o[5], 16) & 0xF8
    except ValueError:
        return bssid
    return ":".join(o[1:5]) + f"/{last:02x}"


def tally(aps, known=None):
    """{code: {"aps": n, "best": strongest dBm}} for the countries the
    access points announce, each router (router()) once. Only a known
    country counts (known: {code: name}, or None for any two capitals)."""
    out, seen = {}, set()
    for ap in aps:
        c = ap.get("country")
        if not isinstance(c, str) or not CODE.fullmatch(c) or (known and c not in known):
            continue
        r = router(ap["bssid"])
        s = ap.get("signal")
        t = out.setdefault(c, {"aps": 0, "best": None})
        if s is not None and (t["best"] is None or s > t["best"]):
            t["best"] = s
        if (r, c) in seen:
            continue
        seen.add((r, c))
        t["aps"] += 1
    return out


def winner(t):
    """The country most access points announce; among a tie, the one with
    the strongest of them. None when none does."""
    if not t:
        return None
    return max(t, key=lambda c: (t[c]["aps"], t[c]["best"] if t[c]["best"] is not None else -1000.0, c))


def moved_to(t, current):
    """A country clearly announced nearby that isn't the one set: at least
    MOVED_MIN_APS access points, and more than half of those announcing
    any."""
    w = winner(t)
    if not w or w == current:
        return None
    n = t[w]["aps"]
    return w if n >= MOVED_MIN_APS and n * 2 > sum(x["aps"] for x in t.values()) else None


class WifiCountry:
    """The state, and a thread that does the work. nm: network.py's Nmcli
    (the scan is asked of NetworkManager). net_state: the network's wire()
    (for whether the console is online, for moved). scanned: called once a
    country is set, so the list of networks is read again with it."""

    def __init__(self, run, log, changed=lambda: None, nm=None, net_state=lambda: {}, scanned=lambda: None,
                 iw=IW, systemctl="systemctl", boot_cmdline=BOOT_CMDLINE, iso_path=ISO3166, regdb_path=REGDB,
                 scan_wait=SCAN_WAIT_S, sleep=None, setup_running=lambda: False,
                 armbian_env=None, extlinux_conf=None, proc_cmdline=None):
        self.run, self.log, self.changed = run, log, changed
        self.setup_running = setup_running
        self.nm, self.net_state, self.scanned = nm, net_state, scanned
        self.iw, self.systemctl, self.boot_cmdline = iw, systemctl, boot_cmdline
        default_boot = boot_cmdline == BOOT_CMDLINE
        self.armbian_env = ARMBIAN_ENV if (armbian_env is None and default_boot) else armbian_env
        self.extlinux_conf = EXTLINUX_CONF if (extlinux_conf is None and default_boot) else extlinux_conf
        self.proc_cmdline = PROC_CMDLINE if (proc_cmdline is None and default_boot) else proc_cmdline
        self.iso_path, self.regdb_path = iso_path, regdb_path
        self.scan_wait = scan_wait
        self.stopping = threading.Event()
        self.sleep = sleep or self.stopping.wait  # a stop ends a wait at once
        self.known = None  # {code: name}, read once
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.thread = None
        self.running = False
        self.device = None
        self.failed_at = None  # when the helper last failed to set one
        self.st = {"state": "unknown", "country": None, "name": None, "how": None, "announced": {}, "aps": None,
                   "error": None}

    # ── what goes out ──
    def wire(self):
        with self.lock:
            st = dict(self.st)
            st["announced"] = dict(st["announced"])
            return st

    def set(self, **kw):
        with self.lock:
            before = dict(self.st)
            self.st.update(kw)
            if "country" in kw:
                self.st["name"] = (self.known or {}).get(kw["country"]) if kw["country"] else None
            after = dict(self.st)
        if before != after:
            if (before["state"], before["country"], before["how"]) != (after["state"], after["country"], after["how"]):
                self.log("wifi_country", **{k: after[k] for k in ("state", "country", "how", "announced", "aps",
                                                                   "error")})
            self.changed()

    def list(self):
        """[(code, name)] for the picker: the United States first."""
        return picker_order(self.known or {})

    # ── asks, from the service's loop ──
    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self.work, name="wifi-country", daemon=True)
        self.thread.start()
        self.jobs.put(("start", {}))

    def stop(self):
        self.running = False
        self.stopping.set()
        self.jobs.put(None)
        if self.thread:
            self.thread.join(5)

    def repick(self):
        """A pick can be changed for another while the first-time setup
        runs: the household's choice, not one A that landed on a row."""
        with self.lock:
            st = dict(self.st)
        return st["state"] == "set" and st["how"] == "picked" and bool(self.setup_running())

    def pick(self, code):
        """The household's choice, while none is set (or picked in this
        setup). (ok, error)."""
        if not isinstance(code, str) or code not in (self.known or {}):
            return False, "unknown_country"
        with self.lock:
            state = self.st["state"]
        if state not in ("unset", "pick", "failed", "finding") and not self.repick():
            return False, "set_already" if state == "set" else "busy" if state == "setting" else "no_wifi"
        self.jobs.put(("pick", {"code": code}))
        return True, None

    def find(self):
        """Look again, while none is set."""
        with self.lock:
            state = self.st["state"]
        if state not in ("unset", "pick", "failed"):
            return False, "set_already" if state == "set" else "busy" if state in ("finding", "setting") else "no_wifi"
        self.jobs.put(("find", {}))
        return True, None

    def after_scan(self):
        """A scan the launcher asked for is in: an announced country is taken
        if none is set yet, or if the console has moved."""
        if self.jobs.qsize() < 2:
            self.jobs.put(("recheck", {}))

    # ── the thread ──
    def work(self):
        while self.running:
            item = self.jobs.get()
            if item is None:
                break
            kind, kw = item
            try:
                getattr(self, "do_" + kind)(**kw)
            except Exception as e:  # noqa: BLE001 -- a bug in one job mustn't stop the next
                import traceback
                self.log("wifi_country_error", job=kind, error=repr(e), trace=traceback.format_exc()[-1500:])
                with self.lock:
                    stuck = self.st["state"] in ("finding", "setting")
                if stuck:
                    self.set(state="failed", error="failed")

    def call(self, args, timeout=CALL_S):
        """(rc, stdout, stderr); rc None when the command isn't there."""
        try:
            r = self.run(args, capture_output=True, timeout=timeout)
        except FileNotFoundError:
            return None, "", "not installed"
        except subprocess.TimeoutExpired:
            return 124, "", "timed out"
        except OSError as e:
            return None, "", str(e)

        def text(b):
            return b.decode("utf-8", "replace") if isinstance(b, bytes) else (b or "")
        return r.returncode, text(r.stdout), text(r.stderr).strip()

    def read(self):
        """(the country set or None, whether iw answered), and the Wi-Fi
        device in self.device. Set is what raspi-config's get_wifi_country
        says: the boot partition's cmdline.txt, else the kernel's global
        domain, a known country either way (00, the world, isn't one)."""
        if self.known is None:
            self.known = countries(self.iso_path, self.regdb_path)
        boot = boot_regdom(self.boot_cmdline, self.armbian_env, self.extlinux_conf, self.proc_cmdline)
        rc, out, _ = self.call([self.iw, "reg", "get"])
        now = reg_get_country(out) if rc == 0 else None
        rc_dev, dev_out, _ = self.call([self.iw, "dev"])
        self.device = first_interface(dev_out) if rc_dev == 0 else None

        def ok(c):
            return bool(c) and c != WORLD and CODE.fullmatch(c) and (not self.known or c in self.known)
        return boot if ok(boot) else now if ok(now) else None, rc == 0

    def do_start(self, tries=DEVICE_TRIES):
        country, iw_ok = self.read()
        if country:
            return self.set(state="set", country=country)
        if iw_ok and not self.device and tries > 1 and self.running:
            # The Wi-Fi driver can come up after this service: looked at
            # again a few times, the launcher told there's none set
            # meanwhile (it waits, rather than show no networks).
            self.set(state="unset", country=None)
            self.sleep(DEVICE_WAIT_S)
            return self.do_start(tries - 1)
        if not iw_ok or not self.device:
            # No iw, or no Wi-Fi: nothing to set, and nothing to wait for.
            return self.set(state="unknown", country=None)
        self.set(state="unset", country=None)
        self.do_find()

    def do_find(self):
        self.set(state="finding", error=None)
        ok, err = self.helper("world")
        if not ok:
            country, _ = self.read()
            if country:
                # Set meanwhile (the helper refuses world then): nothing to do.
                return self.set(state="set", country=country, error=None)
            # No helper, or polkit says no: Wi-Fi stays blocked, and no
            # country could be set however it was found. Said, not asked.
            self.failed_at = time.monotonic()
            return self.set(state="failed", error=err)
        # Every look, not the first that hears a country: the more access
        # points heard, the less one stray router decides.
        heard = {}
        for _ in range(FIND_SCANS):
            if not self.running:
                return
            aps, _ = self.look(scan=True)
            heard.update((a["bssid"], a) for a in aps)
        aps = list(heard.values())
        t = tally(aps, self.known)
        w = winner(t)
        if w:
            return self.apply(w, "announced", t, len(aps))
        # Nothing heard at all (a radio slow to come up, or no Wi-Fi here):
        # not asked yet. The launcher's scans look again.
        self.set(state="pick" if aps else "unset", announced=t, aps=len(aps))

    def look(self, scan):
        """A scan (NetworkManager's: the console's user may ask for one),
        and what the kernel has from it. (access points, tally)."""
        dev = self.device
        if not dev:
            return [], {}
        if scan and self.nm is not None:
            # Too soon after the last, or the device still coming up after
            # the unblock: what's there is read anyway.
            self.nm("dev", "wifi", "rescan", "ifname", dev)
            self.sleep(self.scan_wait)
        rc, out, err = self.call([self.iw, "dev", dev, "scan", "dump"])
        if rc != 0:
            self.log("wifi_country_scan", ok=False, rc=rc, error=(err or "")[:200])
            return [], {}
        aps = parse_scan(out)
        return aps, tally(aps, self.known)

    def do_pick(self, code):
        with self.lock:
            state, t, aps = self.st["state"], dict(self.st["announced"]), self.st["aps"]
        if state not in ("unset", "pick", "failed", "finding") and not self.repick():
            return  # set meanwhile (announced, at the last moment)
        self.apply(code, "picked", t, aps)

    def do_recheck(self):
        with self.lock:
            state, current = self.st["state"], self.st["country"]
        if state == "unknown":
            return self.do_start(tries=1)  # a Wi-Fi device that came up late
        if state == "failed":
            with self.lock:
                error = self.st["error"]
            since = time.monotonic() - self.failed_at if self.failed_at else FAILED_AGAIN_S
            if error not in FOR_GOOD:
                # A passing failure (a busy boot's timeout, D-Bus): the world
                # helper again, now and then. Wi-Fi may still be blocked, and
                # nothing else would unblock it.
                if since >= FIND_AGAIN_S:
                    self.do_find()
                return
            if since < FAILED_AGAIN_S:
                return  # the helper isn't asked again at every scan
        if state in ("unset", "pick", "failed"):
            aps, t = self.look(scan=False)  # the launcher's scan, just done
            w = winner(t)
            if w:
                return self.apply(w, "announced", t, len(aps))
            if aps:
                self.set(announced=t, aps=len(aps), **({"state": "pick"} if state == "unset" else {}))
            return
        if state != "set":
            return
        net = self.net_state() or {}
        if (net.get("wifi") or {}).get("connected") or (net.get("ethernet") or {}).get("connected"):
            return  # online: never touched
        saved = set(net.get("saved") or [])
        if any(n.get("ssid") in saved for n in net.get("networks") or []):
            return  # a network it knows is nearby: it hasn't moved
        aps, t = self.look(scan=False)
        to = moved_to(t, current)
        if to:
            self.log("wifi_country_moved", **{"from": current, "to": to, "announced": t})
            self.apply(to, "moved", t, len(aps))

    def apply(self, code, how, t, aps):
        """The helper sets it; then it's read back."""
        self.set(state="setting", announced=t or {}, aps=aps)
        ok, err = self.helper(code)
        country, _ = self.read()
        if country == code:
            # Set, whatever the helper said of its other steps.
            self.failed_at = None
            self.set(state="set", country=code, how=how, error=None if ok else err)
            self.scanned()
        else:
            self.failed_at = time.monotonic()
            self.set(state="failed", error=err or "not_set", country=country)

    def helper(self, arg):
        """The root helper, through systemd and polkit. (ok, error)."""
        t0 = time.monotonic()
        rc, _, err = self.call([self.systemctl, "--no-ask-password", "start", UNIT.format(arg)], timeout=HELPER_S)
        e = err.lower()
        error = None if rc == 0 else "no_systemctl" if rc is None else "no_helper" if "not found" in e \
            else "denied" if ("access denied" in e or "authentication" in e or "not authorized" in e) else "failed"
        self.log("wifi_country_helper", arg=arg, ok=rc == 0, rc=rc, error=error, detail=err[:300] or None,
                 took_ms=round((time.monotonic() - t0) * 1000))
        return rc == 0, error
