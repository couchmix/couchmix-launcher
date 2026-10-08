"""The time zone (decided 2026-10-08).

A console from the image starts in Raspberry Pi OS's time zone,
Europe/London, and the household's isn't known until the console is
online. So, once:

  - While the never-chosen marker is there (~/couchmix/time-zone-auto:
    image/customize.sh writes it; spike/pi/setup.sh doesn't, so a console
    set up from a computer, the dev Pi, is never changed by itself) and the
    console is online (NetworkManager's connectivity full, network.py),
    the zone is looked up: one HTTPS GET of LOOKUP_URL, which answers with
    the time zone of the address the request comes from. Nothing else is
    sent: no cookie, no identifier, only the request line and its headers.
  - A zone this console has (tzdata's file) is set through
    systemd-timedated (`timedatectl set-timezone`), which polkit lets the
    console's user do and nothing else of timedated's (the rule
    spike/pi/steps/time.sh writes). Then the marker goes: it's never looked
    up again, here or after a restart.
  - A look that fails (no answer, a refusal, an answer that isn't a zone,
    timedated saying no) is tried again later, while still online:
    RETRY_S after the first failure, longer after each, then every hour.
  - The household's choice (Settings > Time zone: a region, then a city,
    from tzdata's zone.tab) is set the same way and takes the marker away
    too. A zone someone chose is never changed by itself.

The zone in use is /etc/localtime's, as timedatectl reads it. The work
(a request, timedatectl) runs on a thread of its own, one job at a time,
so a choice made while a look is out lands after it; changed() tells the
service's loop.
"""

import http.client
import os
import queue
import re
import ssl
import subprocess
import threading
import time
import urllib.parse

from .wificountry import NAMES, iso3166, read_text, sort_key

ZONEINFO = "/usr/share/zoneinfo"
LOCALTIME = "/etc/localtime"
TIMEDATECTL = "timedatectl"
# ipapi.co: free, no key, HTTPS, and the zone alone as plain text
# ("America/Los_Angeles"). worldtimeapi.org/api/ip reset the connection
# when this was written (2026-10-08).
LOOKUP_URL = "https://ipapi.co/timezone/"
LOOKUP_S = 10.0  # the request's timeout; the whole look (a name lookup can hang) gets a few more
RETRY_S = (60.0, 300.0, 1800.0, 3600.0)  # after the 1st, 2nd, 3rd failure; then the last, each time
CALL_S = 20.0
ANSWER_MAX = 256  # bytes of the answer read
# The regions of tzdata's names, as the picker says them.
REGION_NAMES = {"America": "Americas", "Indian": "Indian Ocean"}
ZONE = re.compile(r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}")


def zone_ok(name, zoneinfo=ZONEINFO):
    """A time zone this console has: a tzdata name with its TZif file."""
    if not isinstance(name, str) or not ZONE.fullmatch(name) or name.split("/")[0] in ("posix", "right"):
        return False
    try:
        with open(os.path.join(zoneinfo, name), "rb") as f:
            return f.read(4) == b"TZif"
    except OSError:
        return False


def region_of(zone):
    """The picker's region of a zone: "" for Etc's (UTC and the fixed
    offsets), which belong to none."""
    first = (zone or "").split("/")[0]
    return REGION_NAMES.get(first, first) if "/" in (zone or "") and first != "Etc" else ""


def city_of(zone, country=None):
    """What a zone is called in the picker: its city, and the part of the
    country between when that isn't the country (Knox, Indiana; but
    Buenos Aires, not Buenos Aires, Argentina)."""
    parts = (zone or "").replace("_", " ").split("/")
    city = parts[-1]
    middle = parts[1:-1]
    if middle and middle[0] != country:
        city = f"{city}, {middle[0]}"
    return city


def zone_tab(text, countries):
    """[(zone, region, city, country)] from tzdata's zone.tab, by region
    then city; countries: {code: name} (iso3166.tab's)."""
    out, seen = [], set()
    for line in (text or "").splitlines():
        if line.startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 3 or not ZONE.fullmatch(f[2]) or "/" not in f[2] or f[2] in seen:
            continue
        seen.add(f[2])
        country = countries.get(f[0])
        out.append((f[2], region_of(f[2]), city_of(f[2], country), country or ""))
    return sorted(out, key=lambda z: (sort_key(z[1]), sort_key(z[2]), z[0]))


def zone_of_link(target, zoneinfo=ZONEINFO):
    """The zone /etc/localtime points to ("../usr/share/zoneinfo/Europe/London")."""
    for root in (zoneinfo.rstrip("/") + "/", "/zoneinfo/"):
        if root in (target or ""):
            return target.split(root, 1)[1]
    return None


def lookup(url=LOOKUP_URL, timeout=LOOKUP_S):
    """One GET of url: (what it answered, None) or (None, why not). HTTPS
    with the system's certificates, checked. Only the request line and its
    headers go."""
    u = urllib.parse.urlsplit(url)
    try:
        if u.scheme == "https":
            c = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout,
                                            context=ssl.create_default_context())
        elif u.scheme == "http":  # tests: a local server
            c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
        else:
            return None, "bad_url"
        try:
            c.request("GET", u.path or "/", headers={"User-Agent": "couchmix", "Accept": "text/plain",
                                                     "Connection": "close"})
            r = c.getresponse()
            body = r.read(ANSWER_MAX)
        finally:
            c.close()
    except (OSError, http.client.HTTPException, ValueError) as e:
        return None, type(e).__name__
    if r.status != 200:
        return None, f"http_{r.status}"
    return body.decode("ascii", "replace").strip(), None


class TimeZone:
    """The state, and a thread that does the work. online: whether the
    console is online now (the network's connectivity full). marker: the
    never-chosen marker's path, or None (never looked up)."""

    def __init__(self, run, log, changed=lambda: None, marker=None, online=lambda: False, localtime=LOCALTIME,
                 zoneinfo=ZONEINFO, timedatectl=TIMEDATECTL, url=LOOKUP_URL, fetch=None, clock=time.monotonic):
        self.run, self.log, self.changed, self.online = run, log, changed, online
        self.marker, self.localtime, self.zoneinfo = marker, localtime, zoneinfo
        self.timedatectl, self.url, self.clock = timedatectl, url, clock
        self.fetch = fetch or (lambda: self.fetch_within(LOOKUP_S + 5))
        self.lock = threading.Lock()
        self.jobs = queue.Queue()
        self.thread = None
        self.running = False
        self.zones = None  # [(zone, region, city, country)], read once
        self.looking = False  # a look queued or under way
        self.failures = 0
        self.next_look = 0.0  # clock(): no look before
        self.st = {"zone": None, "region": "", "city": "", "country": "", "auto": False, "busy": None,
                   "how": None, "error": None}

    # ── what goes out ──
    def wire(self):
        with self.lock:
            return dict(self.st)

    def set(self, **kw):
        with self.lock:
            before = dict(self.st)
            self.st.update(kw)
            if "zone" in kw:
                z = next((x for x in self.zones or [] if x[0] == kw["zone"]), None)
                self.st.update(region=z[1] if z else region_of(kw["zone"]),
                               city=z[2] if z else city_of(kw["zone"]) if kw["zone"] else "",
                               country=z[3] if z else "")
            after = dict(self.st)
        if before != after:
            if {k: before[k] for k in ("zone", "auto", "how", "error")} != \
                    {k: after[k] for k in ("zone", "auto", "how", "error")}:
                self.log("time_zone", **{k: after[k] for k in ("zone", "auto", "how", "error")})
            self.changed()

    def list(self):
        """[(zone, region, city, country)] for the picker, by region then city."""
        if self.zones is None:
            countries = {c: NAMES.get(c, n) for c, n in iso3166(
                read_text(os.path.join(self.zoneinfo, "iso3166.tab"))).items()}
            self.zones = zone_tab(read_text(os.path.join(self.zoneinfo, "zone.tab")), countries)
        return self.zones

    def auto(self):
        """Never chosen: the marker's there."""
        return bool(self.marker) and os.path.exists(self.marker)

    def read(self):
        """The zone in use: /etc/localtime's, else Debian's /etc/timezone."""
        try:
            z = zone_of_link(os.readlink(self.localtime), self.zoneinfo)
        except OSError:
            z = None
        if not z:
            z = (read_text(os.path.join(os.path.dirname(self.localtime), "timezone")) or "").strip() or None
        return z if z and ZONE.fullmatch(z) else None

    # ── asks, from the service's loop ──
    def start(self):
        self.list()
        self.set(zone=self.read(), auto=self.auto())
        self.running = True
        self.thread = threading.Thread(target=self.work, name="time-zone", daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        self.jobs.put(None)
        if self.thread:
            self.thread.join(5)

    def poke(self):
        """The network changed, or a while went by: a look, if one's due
        (never chosen, online, not too soon after the last that failed)."""
        if not self.running or self.looking or not self.auto():
            return False
        if not self.online() or self.clock() < self.next_look:
            return False
        self.looking = True
        self.jobs.put(("look", {}))
        return True

    def choose(self, zone):
        """The household's choice. (ok, error)."""
        if not isinstance(zone, str) or zone not in {z[0] for z in self.list()} or not zone_ok(zone, self.zoneinfo):
            return False, "unknown_zone"
        self.jobs.put(("choose", {"zone": zone}))
        return True, None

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
                self.log("time_zone_error", job=kind, error=repr(e), trace=traceback.format_exc()[-1500:])
                self.set(busy=None, error="failed")
            finally:
                if kind == "look":
                    self.looking = False

    def fetch_within(self, seconds):
        """lookup(), given seconds at most: a name lookup can hang far
        longer than the request's own timeout."""
        out = []
        t = threading.Thread(target=lambda: out.append(lookup(self.url, LOOKUP_S)), name="time-zone-lookup",
                             daemon=True)
        t.start()
        t.join(seconds)
        return out[0] if out else (None, "timeout")

    def failed(self, error, **more):
        self.failures += 1
        wait = RETRY_S[min(self.failures, len(RETRY_S)) - 1]
        self.next_look = self.clock() + wait
        self.log("time_zone_look_failed", error=error, again_s=wait, failures=self.failures, **more)
        self.set(busy=None, error=error, zone=self.read(), auto=self.auto())

    def do_look(self):
        if not self.auto():
            return self.set(zone=self.read(), auto=False)
        self.set(busy="looking")
        t0 = self.clock()
        answer, err = self.fetch()
        took = round((self.clock() - t0) * 1000)
        if err:
            return self.failed("lookup_failed", detail=err, took_ms=took)
        if not zone_ok(answer, self.zoneinfo):
            return self.failed("bad_answer", answer=(answer or "")[:64], took_ms=took)
        if not self.auto():
            # Chosen while the look was out: the choice stands.
            self.log("time_zone_looked_up", zone=answer, took_ms=took, used=False)
            return self.set(busy=None, zone=self.read(), auto=False)
        self.log("time_zone_looked_up", zone=answer, took_ms=took, used=True)
        ok, err = self.apply(answer)
        if not ok:
            return self.failed(err, zone_wanted=answer)
        self.failures = 0
        self.unmark()
        self.set(busy=None, zone=self.read(), auto=self.auto(), how="looked_up", error=None)

    def do_choose(self, zone):
        self.set(busy="setting")
        ok, err = self.apply(zone)
        if ok:
            self.unmark()
        self.set(busy=None, zone=self.read(), auto=self.auto(), how="chosen" if ok else self.wire()["how"],
                 error=None if ok else err)

    def unmark(self):
        if not self.marker:
            return
        try:
            os.remove(self.marker)
        except FileNotFoundError:
            pass
        except OSError as e:
            self.log("time_zone_marker", ok=False, error=str(e)[:200])

    def apply(self, zone):
        """timedated sets it (through polkit); then it's read back. (ok, error)."""
        t0 = time.monotonic()
        try:
            r = self.run([self.timedatectl, "--no-ask-password", "set-timezone", zone], capture_output=True,
                         text=True, timeout=CALL_S)
            rc, err = r.returncode, (r.stderr or "").strip()
        except FileNotFoundError:
            rc, err = None, "not installed"
        except subprocess.TimeoutExpired:
            rc, err = 124, "timed out"
        except OSError as e:
            rc, err = None, str(e)
        e = err.lower()
        error = None if rc == 0 else "no_timedatectl" if rc is None else "denied" if (
            "access denied" in e or "authentication" in e or "not authorized" in e) else "failed"
        now = self.read()
        if rc == 0 and now != zone:
            error = "not_set"
        self.log("time_zone_set", zone=zone, ok=error is None, rc=rc, error=error, detail=err[:300] or None,
                 now=now, took_ms=round((time.monotonic() - t0) * 1000))
        return error is None, error
