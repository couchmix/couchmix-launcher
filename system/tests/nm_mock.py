"""python-dbusmock's NetworkManager template, made to join and fail the way
NetworkManager does, for couchmix-system's Wi-Fi tests against the real
nmcli (test_network.py; system/sim/nm/Dockerfile has both).

The template activates any connection at once and has no Update2 (nmcli
1.52's modify). Added here, inside the mock:
  - ActivateConnection checks the connection's network is in range and its
    password is the one the access point takes (World, below). One that
    isn't comes up activating and fails 0.2 s later with NetworkManager's
    reason (7, no secrets; 53, SSID not found), as nmcli reports it; the
    connection that was up on the device goes down first, and with
    autoconnect_back comes back up after the failure, as NetworkManager
    autoconnects it.
  - The hands-on finding of 2026-10-06: with refuse_s, every association
    is refused for that long after a wrong password (reason 7). An
    activation meanwhile stays activating, as NetworkManager keeps trying,
    and is up once the refusal ends. With give_up_s, NetworkManager gives
    an activation that long, then it fails (7: "association took too long"
    three times) and isn't tried again (autoconnect blocked). The real
    nmcli's -w runs out on its own meanwhile ("Timeout expired", rc 3)
    while the activation goes on. Restarts counts activations started over
    while on their way.
  - Joined, the connectivity is full, or limited (portal) for a network
    without internet; with the world's check off (the Pi's NetworkManager,
    no [connectivity] configured), full for any network, as NetworkManager
    says it with no check to run.
  - New connections answer Update2.
"""

import dbus

NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
SETTINGS_PATH = "/org/freedesktop/NetworkManager/Settings"
SETTINGS = "org.freedesktop.NetworkManager.Settings"
CSETTINGS = "org.freedesktop.NetworkManager.Settings.Connection"
AC = "org.freedesktop.NetworkManager.Connection.Active"
DEVICE = "org.freedesktop.NetworkManager.Device"
WIRELESS = "org.freedesktop.NetworkManager.Device.Wireless"
AP = "org.freedesktop.NetworkManager.AccessPoint"
MOCK = "org.freedesktop.DBus.Mock"

# The world, kept on the manager's mock object: {ssid: {"psk", "internet",
# "portal"}}, whether NetworkManager brings the last network back, whether
# it has a connectivity check, how long associations are refused after a
# wrong password, and how long NetworkManager gives an activation (0: no
# end). And the activation itself, a function on the object
# (cm_activate), so a failure's autoconnect goes the same way.
SET_WORLD = r'''
import json
self.world = json.loads(args[0])
self.autoconnect_back = bool(args[1])
self.check = bool(args[2])
self.refuse_s = float(args[3])
self.give_up_s = float(args[4])
self.refused_until = 0.0
self.restarts = 0


def cm_activate(self, conn, dev):
    import time
    import dbusmock
    from gi.repository import GLib
    NM = "org.freedesktop.NetworkManager"
    NM_PATH = "/org/freedesktop/NetworkManager"
    AC = "org.freedesktop.NetworkManager.Connection.Active"
    DEVICE = "org.freedesktop.NetworkManager.Device"
    AP = "org.freedesktop.NetworkManager.AccessPoint"
    WIRELESS = "org.freedesktop.NetworkManager.Device.Wireless"
    if dev == "/":
        dev = [k for k in objects if "/Devices/wlan" in k][0]
    world = getattr(self, "world", {})
    s = dbusmock.get_object(conn).settings
    d = dbusmock.get_object(dev)
    ctype = s["connection"]["type"]
    ssid = bytes(bytearray(s.get("802-11-wireless", {}).get("ssid", b""))).decode() \
        if ctype == "802-11-wireless" else None
    # What was up on the device goes down; one on its way is started over.
    old = d.Get(DEVICE, "ActiveConnection")
    old_conn = None
    if old != "/":
        a = dbusmock.get_object(old)
        if a.Get(AC, "State") == 1:
            self.restarts += 1
        old_conn = a.Get(AC, "Connection")
        self.RemoveActiveConnection(dev, old)
        self.SetProperty(dev, WIRELESS, "ActiveAccessPoint", dbus.ObjectPath("/"))
    aps = list(getattr(d, "access_points", []))
    here = [a for a in aps if bytes(bytearray(dbusmock.get_object(a).Get(AP, "Ssid"))).decode() == ssid]
    want = world.get(ssid, {})
    psk = s.get("802-11-wireless-security", {}).get("psk")
    reason = 0
    if ctype == "802-11-wireless":
        if not here:
            reason = 53
        elif want.get("psk") is not None and str(psk or "") != want["psk"]:
            reason = 7
    n = 0
    acs = self.Get(NM, "ActiveConnections")
    while dbus.ObjectPath(NM_PATH + "/ActiveConnection/m%d" % n) in acs or \
            (NM_PATH + "/ActiveConnection/m%d" % n) in objects:
        n += 1
    path = NM_PATH + "/ActiveConnection/m%d" % n
    spec = here[0] if here else "/"
    self.AddObject(path, AC, {
        "Devices": dbus.Array([dbus.ObjectPath(dev)], signature="o"), "Default6": False, "Default": not reason,
        "Type": ctype, "Vpn": False, "Connection": dbus.ObjectPath(conn), "Master": dbus.ObjectPath("/"),
        "Controller": dbus.ObjectPath("/"), "SpecificObject": dbus.ObjectPath(spec),
        "Uuid": s["connection"]["uuid"], "State": dbus.UInt32(1), "StateFlags": dbus.UInt32(0),
        "Id": s["connection"]["id"], "Ip4Config": dbus.ObjectPath("/"), "Ip6Config": dbus.ObjectPath("/"),
        "Dhcp4Config": dbus.ObjectPath("/"), "Dhcp6Config": dbus.ObjectPath("/")}, [])
    self.object_manager_emit_added(path)
    acs = self.Get(NM, "ActiveConnections")
    acs.append(dbus.ObjectPath(path))
    self.SetProperty(NM_PATH, NM, "ActiveConnections", acs)
    d.Set(DEVICE, "ActiveConnection", dbus.ObjectPath(path))
    d.Set(DEVICE, "State", dbus.UInt32(50))

    def mine():
        """Still the device's activation: not started over since."""
        return path in objects and d.Get(DEVICE, "ActiveConnection") == path

    def up():
        if not mine():
            return False
        a = dbusmock.get_object(path)
        self.SetDeviceActive(dev, path)
        self.SetProperty(dev, WIRELESS, "ActiveAccessPoint", dbus.ObjectPath(spec))
        a.Set(AC, "State", dbus.UInt32(2))
        a.EmitSignal(AC, "StateChanged", "uu", [dbus.UInt32(2), dbus.UInt32(1)])
        c = 2 if want.get("portal") else 4 if want.get("internet", True) else 3
        if not getattr(self, "check", True):
            c = 4  # no check: a default route is full
        self.SetConnectivity(dbus.UInt32(c))
        self.SetProperty(NM_PATH, NM, "State", dbus.UInt32(70 if c == 4 else 60))
        return False

    def fail(why, back):
        if not mine():
            return False
        a = dbusmock.get_object(path)
        d.Set(DEVICE, "StateReason", (dbus.UInt32(120), dbus.UInt32(why)))
        d.Set(DEVICE, "State", dbus.UInt32(120))
        d.EmitSignal(DEVICE, "StateChanged", "uuu", [dbus.UInt32(120), dbus.UInt32(50), dbus.UInt32(why)])
        a.Set(AC, "State", dbus.UInt32(4))
        a.EmitSignal(AC, "StateChanged", "uu", [dbus.UInt32(4), dbus.UInt32(3)])
        self.RemoveActiveConnection(dev, path)
        self.SetConnectivity(dbus.UInt32(1))
        if back and why == 7 and self.refuse_s:
            self.refused_until = time.monotonic() + self.refuse_s  # the access point's lockout
        if back and old_conn is not None and getattr(self, "autoconnect_back", False):
            self.cm_activate(self, old_conn, dev)
        return False

    now = time.monotonic()
    if reason:
        GLib.timeout_add(200, lambda: fail(reason, True))
    else:
        # Up once associations aren't refused; given up on (and not tried
        # again) if NetworkManager's time for it runs out first.
        ok_at = max(now + 0.1, self.refused_until)
        give_up = now + self.give_up_s if self.give_up_s else None
        if give_up is not None and give_up < ok_at:
            GLib.timeout_add(int((give_up - now) * 1000), lambda: fail(7, False))
        else:
            GLib.timeout_add(int((ok_at - now) * 1000), up)
    return dbus.ObjectPath(path)


self.cm_activate = cm_activate
'''

ACTIVATE = "ret = self.cm_activate(self, args[0], args[1])"

# A connection's settings changed in place, as NetworkManager's Update2
# does: the template's Update also brings up any connection it's given
# autoconnect for, with a made-up access point that leaves nmcli waiting.
MERGE = 0x40000000  # a flag of this mock's own, not NetworkManager's
UPDATE2 = """
MERGE = 0x40000000
new = {k: dict(v) for k, v in args[0].items()}
if args[1] & MERGE:  # not NetworkManager's: a test setting a few things (update())
    new = {k: {**self.settings.get(k, {}), **v} for k, v in {**{k: {} for k in self.settings}, **new}.items()}
# A secret the new settings leave out is kept, as NetworkManager keeps it.
sec = self.settings.get("802-11-wireless-security", {})
if "psk" in sec and "psk" not in new.get("802-11-wireless-security", {"psk": None}):
    new["802-11-wireless-security"]["psk"] = sec["psk"]
self.settings = new
self.EmitSignal("org.freedesktop.NetworkManager.Settings.Connection", "Updated", "", [])
ret = dbus.Dictionary({}, signature="sv")
"""

# AddConnection, and an Update2 on what it makes.
ADD = f"""
import dbusmock
p = self.SettingsAddConnection(args[0])
dbusmock.get_object(p).AddMethod({CSETTINGS!r}, "Update2", "a{{sa{{sv}}}}ua{{sv}}", "a{{sv}}", {UPDATE2!r})
ret = p
"""


def install(bus):
    """The overrides, on a running template."""
    mock = dbus.Interface(bus.get_object(NM, NM_PATH), MOCK)
    mock.AddMethod(MOCK, "SetWorld", "sbbdd", "", SET_WORLD)
    mock.AddMethod(MOCK, "Restarts", "", "u", "ret = dbus.UInt32(getattr(self, 'restarts', 0))")
    # nmcli registers a secret agent before it brings a connection up.
    mock.AddObject(NM_PATH + "/AgentManager", "org.freedesktop.NetworkManager.AgentManager", {},
                   [("Register", "s", "", ""), ("RegisterWithCapabilities", "su", "", ""), ("Unregister", "", "", "")])
    mock.AddMethod(NM, "ActivateConnection", "ooo", "o", ACTIVATE)
    sm = dbus.Interface(bus.get_object(NM, SETTINGS_PATH), MOCK)
    sm.AddMethod(SETTINGS, "AddConnection", "a{sa{sv}}", "o", ADD)
    sm.AddMethod(SETTINGS, "AddConnection2", "a{sa{sv}}ua{sv}", "oa{sv}",
                 ADD.replace("ret = p", "ret = (p, dbus.Dictionary({}, signature='sv'))"))
    return mock


def give_update2(bus, path):
    """Update2, on a connection the template's own AddWiFiConnection made."""
    dbus.Interface(bus.get_object(NM, path), MOCK).AddMethod(CSETTINGS, "Update2", "a{sa{sv}}ua{sv}", "a{sv}", UPDATE2)


def update(bus, path, settings):
    """Some of a connection's settings changed, the rest kept (UPDATE2)."""
    bus.get_object(NM, path).Update2(settings, dbus.UInt32(MERGE), dbus.Dictionary({}, signature="sv"),
                                     dbus_interface=CSETTINGS)
