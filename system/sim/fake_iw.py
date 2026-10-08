"""A pretend radio for the Wi-Fi country's tests (milestone 020): `iw` (reg
get, dev, dev X scan dump), the root helper as couchmix-system starts it
(systemctl start couchmix-wifi-country@X.service), and NetworkManager's
rescan, as wificountry.py runs them.

The world: the kernel's global domain ("00" until one is set), the boot
partition's cmdline.txt (a file of the test's), whether the Wi-Fi is
blocked (a fresh Raspberry Pi OS: rfkill default_state=0), and the access
points nearby, each announcing a country or not. The helper does what
system/root/couchmix-wifi-country does to them (that one is checked in a
container: system/sim/wificountry/), or fails as told: "missing" (no unit,
as on a console without system/root/install.sh), "denied" (polkit says no).
A blocked radio hears nothing. The iw output is iw 6.9's, as the Pi prints
it (system/tests/iw/ has its recordings).
"""

import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
IW_DIR = os.path.join(os.path.dirname(HERE), "tests", "iw")


def recorded(name):
    with open(os.path.join(IW_DIR, name)) as f:
        return f.read()


def ap(n, ssid, signal, freq=2412.0, country="US", bss=0):
    """An access point: n makes its router's BSSID, and bss (0-7) the
    router's other networks' (a guest network, the other band), as
    routers number them: the next addresses."""
    return {"bssid": "02:00:00:%02x:%02x:%02x" % (n >> 8, n & 0xff, bss), "ssid": ssid, "signal": float(signal),
            "freq": float(freq), "country": country}


def dump(aps, associated=None):
    """aps as `iw dev wlan0 scan dump` prints them, with the fields
    wificountry.py reads and some it doesn't, as iw has them."""
    out = []
    for a in aps:
        out.append(f"BSS {a['bssid']}(on wlan0)" + (" -- associated" if a["bssid"] == associated else ""))
        out.append("\tlast seen: 132001.894s [boottime]")
        out.append("\tTSF: 0 usec (0d, 00:00:00)")
        out.append(f"\tfreq: {a['freq']:.1f}")
        out.append("\tbeacon interval: 100 TUs")
        out.append("\tcapability: ESS Privacy ShortSlotTime RadioMeasure (0x1411)")
        out.append(f"\tsignal: {a['signal']:.2f} dBm")
        out.append("\tlast seen: 1812 ms ago")
        out.append(f"\tSSID: {a['ssid']}")
        out.append("\tSupported rates: 1.0* 2.0* 5.5* 11.0* 6.0 9.0 12.0 18.0 ")
        out.append("\tDS Parameter set: channel 1")
        if a.get("country") is not None:
            out.append(f"\tCountry: {a['country']}\tEnvironment: Indoor/Outdoor")
            out.append("\t\tChannels [1 - 11] @ 30 dBm")
        out.append("\tRSN:\t * Version: 1")
        out.append("\t\t * Group cipher: CCMP")
    return "\n".join(out) + ("\n" if out else "")


WORLD = {"reg": "00", "device": "wlan0", "blocked": True, "aps": [], "helper": "ok", "iw": True}


class Fake:
    """run(args) for the commands wificountry.py runs; everything else is
    handed to other (or isn't there). boot: the cmdline.txt file."""

    def __init__(self, boot, world=None, other=None):
        self.boot = boot
        self.w = dict(WORLD, **(world or {}))
        self.other = other
        self.helper_runs = []  # each start of the helper's unit: its instance
        self.rescans = 0
        self.hold = None  # a threading.Event the world helper waits for, so a test sees "finding"
        self.before_world = None  # called as the world helper starts: something else setting a country

    def ok(self, args, out=""):
        return subprocess.CompletedProcess(args, 0, out, "")

    def run(self, args, **kw):
        if args[0] == "iw" or args[0].endswith("/iw"):
            if not self.w["iw"]:
                raise FileNotFoundError(args[0])
            return self.iw(args)
        if args[0] == "systemctl" and len(args) >= 4 and args[2] == "start" and \
                args[3].startswith("couchmix-wifi-country@"):
            return self.helper(args)
        if args[0] == "nmcli" and args[1:4] == ["dev", "wifi", "rescan"]:
            self.rescans += 1
            if self.other:
                return self.other(args, **kw)
            return self.ok(args)
        if self.other:
            return self.other(args, **kw)
        raise FileNotFoundError(args[0])

    def iw(self, args):
        a = args[1:]
        if a == ["reg", "get"]:
            text = recorded("world-reg-get.txt")
            if self.w["reg"] != "00":  # the Pi's, the country swapped in
                text = recorded("pi5-reg-get-us.txt").replace("country US:", f"country {self.w['reg']}:")
            return self.ok(args, text)
        if a == ["dev"]:
            return self.ok(args, recorded("pi5-iw-dev.txt") if self.w["device"] else "")
        if len(a) == 4 and a[0] == "dev" and a[2:] == ["scan", "dump"]:
            if a[1] != self.w["device"]:
                return subprocess.CompletedProcess(args, 237, "", "command failed: No such device (-19)\n")
            if self.w["blocked"]:
                return subprocess.CompletedProcess(args, 156, "", "command failed: Network is down (-100)\n")
            aps = self.w["aps"]
            return self.ok(args, aps if isinstance(aps, str) else dump(aps))
        return subprocess.CompletedProcess(args, 1, "", f"iw: not pretended: {' '.join(a)}\n")

    def helper(self, args):
        unit = args[3]
        arg = unit[len("couchmix-wifi-country@"):-len(".service")]
        self.helper_runs.append(arg)
        how = self.w["helper"]
        if how == "missing":
            return subprocess.CompletedProcess(args, 5, "", f"Failed to start {unit}: Unit couchmix-wifi-country@.service "
                                                            "not found.\n")
        if how == "denied":
            return subprocess.CompletedProcess(args, 4, "", f"Failed to start {unit}: Access denied\n")
        if how == "fail_once":  # a passing failure: a timeout in a busy boot, say
            self.w["helper"] = "ok"
            return subprocess.CompletedProcess(args, 1, "", f"Job for {unit} failed because a timeout was exceeded.\n")
        if arg == "world":
            if self.hold is not None:
                self.hold.wait(30)
            if self.before_world:
                self.before_world()
            if self.boot_country() or self.w["reg"] != "00":
                return subprocess.CompletedProcess(args, 1, "", f"Job for {unit} failed because the control process "
                                                                "exited with error code.\n")
            self.w["blocked"] = False
            return self.ok(args)
        if not re.fullmatch(r"[A-Z]{2}", arg):
            return subprocess.CompletedProcess(args, 1, "", f"Job for {unit} failed.\n")
        with open(self.boot) as f:
            line = f.read().rstrip("\n")
        line = re.sub(r"\s*cfg80211\.ieee80211_regdom=\S*", "", line) + f" cfg80211.ieee80211_regdom={arg}"
        with open(self.boot, "w") as f:
            f.write(line + "\n")
        self.w["reg"], self.w["blocked"] = arg, False
        return self.ok(args)

    def boot_country(self):
        try:
            with open(self.boot) as f:
                m = re.findall(r"cfg80211\.ieee80211_regdom=(\S+)", f.read())
        except OSError:
            return None
        return m[-1] if m else None
