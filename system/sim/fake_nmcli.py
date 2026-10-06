"""A pretend nmcli for the sims and couchmix-system's tests (milestone 018):
the few commands couchmix_system/network.py runs, answered as nmcli 1.52
answers them in terse mode (checked against the real one, over
python-dbusmock's NetworkManager, in system/tests/test_network.py).

The world it pretends: devices (a Wi-Fi and an Ethernet, as on the Pi,
with the Pi's loopback and P2P device), access points (each with the
password it takes, and whether it reaches the internet), saved
connections, and which are up. Joining takes join_s seconds; a wrong
password, a network out of range and one with no internet go as
NetworkManager has them go. With "autoconnect_back" a failed join leaves
NetworkManager bringing the last network back by itself, as it does, and
with "back_s" that takes a while (activating meanwhile, as the real one
is). With "check_hangs" its connectivity check never answers. With
"check": false NetworkManager has no connectivity check (the
Pi's: no [connectivity] configured): it says full for any network that's
up, and ConnectivityCheckAvailable (dbus-send) is false; truth() is what
a probe of the internet would find.

As a command (system/sim/bin/nmcli) the world is nmcli.json in
$COUCHMIX_FAKE_DIR (default $XDG_RUNTIME_DIR/couchmix-fakes), made with
WORLD if it isn't there, and kept between calls; tests use Fake directly.
`nmcli monitor` prints a line whenever the file changes.
"""

import copy
import json
import os
import subprocess
import sys
import time
import uuid as uuidlib

import fake_wlr_randr

WORLD = {
    "devices": [{"name": "wlan0", "type": "wifi"}, {"name": "eth0", "type": "ethernet", "plugged": False}],
    "aps": [
        {"ssid": "Couchmix Home", "signal": 78, "security": "WPA2", "psk": "living room", "internet": True},
        {"ssid": "Upstairs", "signal": 61, "security": "WPA1 WPA2", "psk": "up the stairs", "internet": True},
        {"ssid": "Neighbours 5G", "signal": 44, "security": "WPA2 WPA3", "psk": "not yours!", "internet": True},
        {"ssid": "Cafe Guest", "signal": 30, "security": "", "internet": False, "portal": True},
        {"ssid": "Printer-7F3A", "signal": 22, "security": "WPA2", "psk": "printer123", "internet": False},
        {"ssid": "Garage", "signal": 15, "security": "WEP", "psk": "12345"},
    ],
    "profiles": [{"id": "netplan-wlan0-Couchmix Home", "uuid": "d3282e97-a39d-3695-b00b-256b8f0ce711",
                  "ssid": "Couchmix Home", "psk": "living room", "key_mgmt": "wpa-psk", "autoconnect": True}],
    "active": {"wlan0": "d3282e97-a39d-3695-b00b-256b8f0ce711", "eth0": None},
    "join_s": 1.5,
    "autoconnect_back": True,
    "back_s": 0,
    "check": True,
}
ETH_UUID = "75a1216a-9d1a-30cd-8aca-ace5526ec021"
LO_UUID = "d85d19f3-4107-4beb-b6dc-72dd3052716f"
TYPES = {"wifi": "802-11-wireless", "ethernet": "802-3-ethernet", "loopback": "loopback"}


def esc(v):
    return str(v).replace("\\", "\\\\").replace(":", "\\:")


class Fake:
    def __init__(self, world=None, sleep=time.sleep):
        self.w = copy.deepcopy(world if world is not None else WORLD)
        self.sleep = sleep
        self.calls = []  # every argv, for tests

    # ── the world ──
    def dev(self, name):
        return next((d for d in self.w["devices"] if d["name"] == name), None)

    def wifi(self):
        return next((d for d in self.w["devices"] if d["type"] == "wifi"), None)

    def profile(self, uuid):
        return next((p for p in self.w["profiles"] if p["uuid"] == uuid), None)

    def ap(self, ssid):
        return next((a for a in self.w["aps"] if a["ssid"] == ssid), None)

    def eth_profile(self):
        return {"id": "netplan-eth0", "uuid": ETH_UUID, "type": "ethernet", "autoconnect": True}

    def settle(self):
        """An autoconnect under way (back_s) that's done by now."""
        for dev, (uuid, until) in list((self.w.get("activating") or {}).items()):
            if time.monotonic() >= until:
                del self.w["activating"][dev]
                if self.profile(uuid) and not self.w["active"].get(dev):
                    self.w["active"][dev] = uuid

    def activating(self, dev):
        a = (self.w.get("activating") or {}).get(dev)
        return a[0] if a and self.profile(a[0]) else None

    def connectivity(self):
        """As NetworkManager says it: with no check (check false), full for
        anything that's up."""
        if self.w.get("check", True) is False:
            up = any(self.w["active"].get(d["name"]) and (d["type"] != "ethernet" or d.get("plugged"))
                     for d in self.w["devices"])
            return "full" if up else "none"
        return self.truth()

    def truth(self):
        """What the internet says: what a working check, or a probe, finds."""
        eth = next((d for d in self.w["devices"] if d["type"] == "ethernet"), None)
        if eth and eth.get("plugged") and self.w["active"].get(eth["name"]):
            return "full"
        w = self.wifi()
        up = self.profile(self.w["active"].get(w["name"])) if w else None
        if up:
            a = self.ap(up["ssid"]) or {}
            return "full" if a.get("internet") else "portal" if a.get("portal") else "limited"
        return "none"

    def dev_rows(self):
        rows = []
        for d in self.w["devices"]:
            up = self.w["active"].get(d["name"])
            if d["type"] == "ethernet":
                if not d.get("plugged"):
                    rows.append([d["name"], "ethernet", "unavailable", ""])
                else:
                    rows.append([d["name"], "ethernet", "connected" if up else "disconnected",
                                 "netplan-eth0" if up else ""])
            else:
                p = self.profile(up)
                going = None if p else self.profile(self.activating(d["name"]))
                if going:
                    rows.append([d["name"], "wifi", "connecting (getting IP configuration)", going["id"]])
                else:
                    rows.append([d["name"], "wifi", "connected" if p else "disconnected", p["id"] if p else ""])
        rows.append(["lo", "loopback", "connected (externally)", "lo"])
        rows.append(["p2p-dev-wlan0", "wifi-p2p", "disconnected", ""])
        return rows

    def con_rows(self):
        out = []
        for p in self.w["profiles"]:
            dev = next((k for k, v in self.w["active"].items() if v == p["uuid"]), "")
            going = next((k for k in self.w["active"] if self.activating(k) == p["uuid"]), "") if not dev else ""
            out.append({"NAME": p["id"], "UUID": p["uuid"], "TYPE": TYPES["wifi"], "DEVICE": dev or going,
                        "AUTOCONNECT": "yes" if p["autoconnect"] else "no", "ACTIVE": "yes" if dev or going else "no",
                        "STATE": "activated" if dev else "activating" if going else ""})
        out.append({"NAME": "lo", "UUID": LO_UUID, "TYPE": "loopback", "DEVICE": "lo", "AUTOCONNECT": "no",
                    "ACTIVE": "yes", "STATE": "activated"})
        eth_up = next((k for k, v in self.w["active"].items() if v == ETH_UUID), "")
        out.append({"NAME": "netplan-eth0", "UUID": ETH_UUID, "TYPE": TYPES["ethernet"], "DEVICE": eth_up,
                    "AUTOCONNECT": "yes", "ACTIVE": "yes" if eth_up else "no", "STATE": "activated" if eth_up else ""})
        # Active first, as nmcli lists them.
        return sorted(out, key=lambda r: r["ACTIVE"] != "yes")

    # ── nmcli ──
    def run(self, argv, **kw):
        """subprocess.run's way: argv starts with the command's name. Also
        dbus-send's question for ConnectivityCheckAvailable."""
        if os.path.basename(argv[0]) == "dbus-send":
            rc, out, err = self.dbus_send(list(argv[1:]))
        elif self.w.get("check_hangs") and [a for a in argv[1:] if not a.startswith("-")][-3:] == \
                ["networking", "connectivity", "check"]:
            # NetworkManager's check on a network that drops what it's sent.
            self.calls.append(list(argv[1:]))
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        else:
            rc, out, err = self.nmcli(list(argv[1:]))
        return subprocess.CompletedProcess(argv, rc, out, err)

    def dbus_send(self, args):
        if args[-1:] != ["string:ConnectivityCheckAvailable"]:
            return 1, "", "Error org.freedesktop.DBus.Error.UnknownMethod: not pretended\n"
        v = "true" if self.w.get("check", True) is not False else "false"
        return 0, ("method return time=1.0 sender=:1.10 -> destination=:1.99 serial=5 reply_serial=2\n"
                   f"   variant       boolean {v}\n"), ""

    def nmcli(self, args):
        self.calls.append(list(args))
        self.settle()
        fields, values, wait = None, False, None
        while args and args[0].startswith("-"):
            a = args.pop(0)
            if a in ("-t", "--terse"):
                continue
            if a in ("-f", "--fields"):
                fields = args.pop(0).split(",")
            elif a in ("-g", "--get-values"):
                fields, values = args.pop(0).split(","), True
            elif a in ("-w", "--wait"):
                wait = float(args.pop(0))
            elif a == "--version":
                return 0, "nmcli tool, version 1.52.1 (fake)\n", ""
            else:
                return 2, "", f"Error: Option '{a}' is unknown.\n"
        if not args:
            return 2, "", "Error: no command.\n"
        cmd = args[0]
        if cmd in ("d", "dev", "device"):
            return self.device(args[1:], fields)
        if cmd in ("c", "con", "connection"):
            return self.connection(args[1:], fields, values, wait)
        if cmd in ("n", "networking"):
            if args[1:2] == ["connectivity"]:
                return 0, self.connectivity() + "\n", ""
        if cmd == "monitor":
            return 0, "", ""
        return 2, "", f"Error: argument '{cmd}' not understood.\n"

    def table(self, rows, fields):
        return "".join(":".join(esc(r.get(f, "")) for f in fields) + "\n" for r in rows)

    def device(self, args, fields):
        if not args or args[0] in ("status", "s"):
            names = ["DEVICE", "TYPE", "STATE", "CONNECTION"]
            rows = [dict(zip(names, r)) for r in self.dev_rows()]
            return 0, self.table(rows, fields or names), ""
        if args[:2] == ["wifi", "rescan"]:
            return 0, "", ""
        if args[:2] == ["wifi", "list"]:
            w = self.wifi()
            up = self.profile(self.w["active"].get(w["name"])) if w else None
            rows = [{"IN-USE": "*" if up and up["ssid"] == a["ssid"] else " ", "SSID": a["ssid"],
                     "SIGNAL": str(a["signal"]), "SECURITY": a["security"] or "--",
                     "BSSID": "00:11:22:33:44:%02X" % i} for i, a in enumerate(self.w["aps"])]
            rows.sort(key=lambda r: -int(r["SIGNAL"]))
            return 0, self.table(rows, fields or ["IN-USE", "SSID", "SIGNAL", "SECURITY"]), ""
        return 2, "", f"Error: argument '{args[0]}' not understood.\n"

    def find(self, args):
        """A connection named by "uuid U", "id N" or plain N."""
        if len(args) >= 2 and args[0] in ("uuid", "id"):
            key, val = args[0], args[1]
            rest = args[2:]
        else:
            key, val, rest = "id", args[0] if args else "", args[1:]
        p = next((p for p in self.w["profiles"] if (p["uuid"] if key == "uuid" else p["id"]) == val), None)
        return p, rest

    def connection(self, args, fields, values, wait):
        sub = args[0] if args else "show"
        if sub in ("show", "s") and (len(args) <= 1 or args[1] == "--active"):
            rows = self.con_rows()
            if len(args) > 1:
                rows = [r for r in rows if r["ACTIVE"] == "yes"]
            return 0, self.table(rows, fields or ["NAME", "UUID", "TYPE", "DEVICE"]), ""
        if sub in ("show", "s"):
            p, _ = self.find(args[1:])
            if not p:
                return 10, "", "Error: " + " ".join(args[1:]) + " - no such connection profile.\n"
            props = {"802-11-wireless.ssid": p["ssid"], "connection.id": p["id"], "connection.uuid": p["uuid"],
                     "802-11-wireless-security.key-mgmt": p.get("key_mgmt") or "",
                     "connection.autoconnect": "yes" if p["autoconnect"] else "no"}
            if values:
                return 0, "".join(esc(props.get(f, "")) + "\n" for f in fields or []), ""
            return 0, "".join(f"{k}:{esc(v)}\n" for k, v in props.items()), ""
        if sub == "add":
            return self.add(args[1:])
        if sub == "up":
            return self.up(args[1:], wait)
        if sub in ("modify", "mod"):
            p, rest = self.find(args[1:])
            if not p:
                return 10, "", "Error: unknown connection.\n"
            for k, v in zip(rest[::2], rest[1::2]):
                if k in ("connection.id", "con-name"):
                    p["id"] = v
                elif k in ("connection.autoconnect", "autoconnect"):
                    p["autoconnect"] = v == "yes"
                elif k in ("wifi-sec.psk", "802-11-wireless-security.psk"):
                    p["psk"] = v
            return 0, "", ""
        if sub in ("delete", "del"):
            p, _ = self.find(args[1:])
            if not p:
                return 10, "", "Error: unknown connection.\n"
            self.w["profiles"].remove(p)
            for k, v in list(self.w["active"].items()):
                if v == p["uuid"]:
                    self.w["active"][k] = None
            return 0, f"Connection '{p['id']}' ({p['uuid']}) successfully deleted.\n", ""
        return 2, "", f"Error: argument '{sub}' not understood.\n"

    def add(self, args):
        opts = dict(zip(args[::2], args[1::2]))
        if opts.get("type") not in ("wifi", "802-11-wireless") or "ssid" not in opts:
            return 2, "", "Error: only wifi connections here.\n"
        u = str(uuidlib.uuid4())
        name = opts.get("con-name") or opts["ssid"]
        self.w["profiles"].append({"id": name, "uuid": u, "ssid": opts["ssid"],
                                   "psk": opts.get("wifi-sec.psk"), "key_mgmt": opts.get("wifi-sec.key-mgmt"),
                                   "autoconnect": opts.get("connection.autoconnect", "yes") == "yes"})
        return 0, f"Connection '{name}' ({u}) successfully added.\n", ""

    def up(self, args, wait):
        p, rest = self.find(args)
        if not p:
            return 10, "", "Error: unknown connection.\n"
        opts = dict(zip(rest[::2], rest[1::2]))
        dev = opts.get("ifname") or self.wifi()["name"]
        old = self.w["active"].get(dev) or self.activating(dev)
        (self.w.get("activating") or {}).pop(dev, None)  # one on its way is started over
        self.sleep(float(self.w.get("join_s") or 0))
        a = self.ap(p["ssid"])
        fail = None
        if a is None:
            fail = "The Wi-Fi network could not be found"
        elif a.get("security") and (p.get("psk") or "") != a.get("psk"):
            fail = "Secrets were required, but not provided"
        if fail:
            # NetworkManager deactivates what was up on the device first.
            self.w["active"][dev] = None
            if self.w.get("autoconnect_back") and old and old != p["uuid"]:
                o = self.profile(old)
                if o and o["autoconnect"] and self.ap(o["ssid"]):
                    if self.w.get("back_s"):
                        self.w.setdefault("activating", {})[dev] = [old, time.monotonic() + self.w["back_s"]]
                    else:
                        self.w["active"][dev] = old
            hint = f"Hint: use 'journalctl -xe NM_CONNECTION={p['uuid']} + NM_DEVICE={dev}' to get more details.\n"
            return 4, "", f"Error: Connection activation failed: {fail}.\n{hint}"
        self.w["active"][dev] = p["uuid"]
        return 0, "Connection successfully activated (D-Bus active path: " \
                  "/org/freedesktop/NetworkManager/ActiveConnection/7)\n", ""


# ── as a command ──

def state_path():
    return os.path.join(os.path.dirname(fake_wlr_randr.state_path()), "nmcli.json")


def load():
    try:
        with open(state_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return copy.deepcopy(WORLD)


def save(world):
    path = state_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(world, f, indent=1)
    os.replace(tmp, path)


def monitor():
    """A line whenever the world changes, until killed."""
    last = None
    while True:
        try:
            m = os.stat(state_path()).st_mtime_ns
        except OSError:
            m = None
        if last is not None and m != last:
            print("wlan0: changed", flush=True)
        last = m
        time.sleep(0.25)


def main(argv):
    if argv[:1] == ["monitor"]:
        return monitor()
    fake = Fake(load())
    rc, out, err = fake.nmcli(list(argv))
    if fake.calls and fake.calls[-1][:1] and any(c in fake.calls[-1] for c in ("add", "up", "modify", "delete")):
        save(fake.w)
    elif not os.path.exists(state_path()):
        save(fake.w)
    sys.stdout.write(out)
    sys.stderr.write(err)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
