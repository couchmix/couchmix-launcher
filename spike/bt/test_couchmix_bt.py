#!/usr/bin/env python3
"""Tests for couchmix_bt.py.

BluezTest runs the manager against python-dbusmock's bluez5 template on a
private system bus. The template is shallow where Couchmix cares: Pair never
calls the agent, there's no Bonded, discovery finds nothing by itself, and
nothing fails. So each test extends it at runtime: AddDevice plus
UpdateProperties for pads that turn up during discovery, AddMethod for Pair
and Connect that fail or bond the way a test needs, and a CallAgent helper
that calls the manager's agent from the mock, which owns org.bluez, the way
bluetoothd does. Run them in Docker (from spike/):

    bt/run-tests.sh
    bt/run-tests.sh BluezTest.test_repair_after_already_exists

FakeBackendTest needs only Python, so it also runs on the Mac:

    python3 bt/test_couchmix_bt.py FakeBackendTest

Set CMBT_VERBOSE=1 to print the manager's and the mock's logs after each test.
"""

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BT = os.path.join(HERE, "couchmix_bt.py")

try:
    import dbus
    import dbusmock
except ImportError:
    dbus = dbusmock = None

DEVICE = "org.bluez.Device1"
ADAPTER = "org.bluez.Adapter1"
AGENT_MANAGER = "org.bluez.AgentManager1"
PROPS = "org.freedesktop.DBus.Properties"
TEST_IFACE = "com.couchmix.Test"
AGENT_PATH = "/couchmix/bt/agent"
ADAPTER_PATH = "/org/bluez/hci0"
HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
GAMEPAD_CLASS = 0x002508
KEYBOARD_CLASS = 0x002540


def wait_until(fn, timeout=10.0, what="condition"):
    deadline = time.monotonic() + timeout
    while True:
        v = fn()
        if v:
            return v
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.05)


class Client:
    """A socket client, like the supervisor will be: replies come back in
    order, events queue up and can be waited for in sequence."""

    def __init__(self, path, timeout=10.0):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(path)
                break
            except OSError:
                self.sock.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.replies = queue.Queue()
        self.events = []
        self.cursor = 0
        self.cond = threading.Condition()
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        try:
            for line in self.sock.makefile("rb"):
                msg = json.loads(line)
                if "event" in msg:
                    with self.cond:
                        self.events.append(msg)
                        self.cond.notify_all()
                else:
                    self.replies.put(msg)
        except (OSError, ValueError):
            pass

    def cmd(self, cmd, **kw):
        self.sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        reply = self.replies.get(timeout=15)
        assert reply.get("reply_to") == cmd, reply
        return reply

    @staticmethod
    def matches(e, event, match):
        return e["event"] == event and all(e.get(k) == v for k, v in match.items())

    def wait(self, event, timeout=10.0, **match):
        """The next event like this after the last one waited for."""
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for i in range(self.cursor, len(self.events)):
                    if self.matches(self.events[i], event, match):
                        self.cursor = i + 1
                        return self.events[i]
                left = deadline - time.monotonic()
                if left <= 0:
                    raise AssertionError(f"no {event} {match}; events: {self.events[self.cursor:]}")
                self.cond.wait(left)

    def all(self, event, **match):
        with self.cond:
            return [e for e in self.events if self.matches(e, event, match)]

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class ManagerProcess:
    def __init__(self, tmp, backend, extra):
        self.sock = os.path.join(tmp, "bt.sock")
        self.log_path = os.path.join(tmp, "manager.log")
        cmd = [sys.executable, BT, "--backend", backend, "--socket", self.sock, "--results", tmp,
               "--prompt-timeout", "2", "--connect-delay", "0.1", "--bonded-wait", "0.5",
               "--pair-window", "10", *extra]
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.log.close()
        return self.proc.returncode


# ─── Code run inside the mock (python-dbusmock AddMethod snippets) ────────
# They run with `self` as the mock object, `args`, the `dbus` module and the
# mock's `objects` table.

# Pair the way BlueZ does once the adapter is bondable: Paired and Bonded.
# Also records whether discovery was still running at the time.
PAIR = """
props = self.props["org.bluez.Device1"]
self.discovering_at_pair = bool(objects[props["Adapter"]].props["org.bluez.Adapter1"]["Discovering"])
if props["Paired"]:
    raise dbus.exceptions.DBusException("Already Exists", name="org.bluez.Error.AlreadyExists")
self.UpdateProperties("org.bluez.Device1", {"Paired": dbus.Boolean(True), "Bonded": dbus.Boolean(BONDED)})
"""
PAIR_OK = PAIR.replace("BONDED", "True")
PAIR_NOT_BONDED = PAIR.replace("BONDED", "False")


def pair_error(name):
    return f'raise dbus.exceptions.DBusException("pairing failed", name="{name}")'


def connect_flaky(failures):
    return f"""
self.connect_tries = getattr(self, "connect_tries", 0) + 1
if self.connect_tries <= {failures}:
    raise dbus.exceptions.DBusException("Page Timeout", name="org.bluez.Error.Failed")
self.UpdateProperties("org.bluez.Device1", {{"Connected": dbus.Boolean(True)}})
"""


def pair_asking_agent(manager_bus_name, device_path):
    """Pair that, like bluetoothd mid-bond, asks the default agent first."""
    return f"""
try:
    self.connection.call_blocking("{manager_bus_name}", "{AGENT_PATH}", "org.bluez.Agent1",
        "RequestConfirmation", "ou", [dbus.ObjectPath("{device_path}"), dbus.UInt32(123456)], timeout=5)
    self.agent_said = "ok"
except dbus.exceptions.DBusException as e:
    self.agent_said = e.get_dbus_name()
""" + PAIR_OK


# Call the manager's agent from the mock (the org.bluez owner) without
# blocking the mock, so the test can answer the prompt in the meantime.
CALL_AGENT = """
bus_name, method, device, extra = args
if not hasattr(self, "agent_replies"):
    self.agent_replies = {}
key = str(len(self.agent_replies))
self.agent_replies[key] = ""
if method == "AuthorizeService":
    sig, values = "os", [dbus.ObjectPath(device), str(extra)]
elif method == "RequestConfirmation":
    sig, values = "ou", [dbus.ObjectPath(device), dbus.UInt32(int(extra or 0))]
elif method == "Cancel":
    sig, values = "", []
else:  # RequestAuthorization, RequestPinCode, RequestPasskey
    sig, values = "o", [dbus.ObjectPath(device)]
def ok(*r, _s=self, _k=key):
    _s.agent_replies[_k] = "ok " + " ".join(str(x) for x in r)
def err(e, _s=self, _k=key):
    _s.agent_replies[_k] = "error " + e.get_dbus_name()
self.connection.call_async(bus_name, "/couchmix/bt/agent", "org.bluez.Agent1", method, sig, values, ok, err)
ret = key
"""
AGENT_REPLY = 'ret = self.agent_replies.get(args[0], "")'
GET_ATTR = 'ret = str(getattr(self, args[0], ""))'

# Adapter discovery calls that take a while to answer, as BlueZ's do while
# the controller works. The mock blocks meanwhile, which is fine: the
# manager is a separate process.
SLOW_START_DISCOVERY = """
time.sleep(1.0)
self.UpdateProperties("org.bluez.Adapter1", {"Discovering": dbus.Boolean(True)})
"""
SLOW_STOP_DISCOVERY = """
time.sleep(1.0)
self.UpdateProperties("org.bluez.Adapter1", {"Discovering": dbus.Boolean(False)})
"""

# RemoveDevice on a connected pad whose link is dying: BlueZ answers only
# once the disconnect completes, which can take as long as the link
# supervision timeout.
SLOW_REMOVE_DEVICE = """
time.sleep(5.5)
self.RemoveObject(args[0])
objects["/"].EmitSignal("org.freedesktop.DBus.ObjectManager", "InterfacesRemoved", "oas",
                        [dbus.ObjectPath(args[0]), ["org.bluez.Device1"]])
"""

# BlueZ with AlwaysPairable=false: the adapter stops being bondable when the
# last agent goes away.
UNREGISTER_CLEARS_PAIRABLE = """
self.agent_paths.remove(args[0])
objects["/org/bluez/hci0"].UpdateProperties("org.bluez.Adapter1", {"Pairable": dbus.Boolean(False)})
"""


@unittest.skipIf(dbusmock is None, "needs python-dbusmock and dbus-python (run bt/run-tests.sh)")
class BluezTest(dbusmock.DBusTestCase if dbusmock else unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.start_system_bus()
        cls.dbus_con = cls.get_dbus(system_bus=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmbt-")
        self.mgr = None
        self.client = None
        self.mock_proc = None
        self.start_bluez()

    def tearDown(self):
        if self.client:
            self.client.close()
        if self.mgr:
            self.mgr.stop()
        self.stop_bluez()
        if os.environ.get("CMBT_VERBOSE"):
            for name in ("manager.log", "bluez-mock.log"):
                path = os.path.join(self.tmp, name)
                if os.path.exists(path):
                    with open(path) as f:
                        print(f"\n--- {self._testMethodName}: {name}\n" + f.read())
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ── the mock ──
    def start_bluez(self, pairable=False):
        self.mock_log = open(os.path.join(self.tmp, "bluez-mock.log"), "a")
        self.mock_proc, obj = self.spawn_server_template("bluez5", {}, stdout=self.mock_log)
        self.bluez = dbus.Interface(obj, "org.bluez.Mock")
        self.bluez.AddAdapter("hci0", "couchmix")
        # The Pi after boot: no agent registered, so not pairable.
        self.mock(ADAPTER_PATH).UpdateProperties(ADAPTER, {"Pairable": dbus.Boolean(pairable)})
        root = self.mock("/")
        root.AddMethod(TEST_IFACE, "CallAgent", "ssss", "s", CALL_AGENT)
        root.AddMethod(TEST_IFACE, "AgentReply", "s", "s", AGENT_REPLY)

    def stop_bluez(self):
        if self.mock_proc and self.mock_proc.poll() is None:
            self.mock_proc.terminate()
            self.mock_proc.wait()
        self.mock_log.close()

    def mock(self, path):
        return dbus.Interface(self.dbus_con.get_object("org.bluez", path), dbusmock.MOCK_IFACE)

    def helpers(self, path):
        return dbus.Interface(self.dbus_con.get_object("org.bluez", path), TEST_IFACE)

    def prop(self, path, iface, name):
        return self.dbus_con.get_object("org.bluez", path).Get(iface, name, dbus_interface=PROPS)

    def calls(self, path, method):
        return [list(args) for _, m, args in self.mock(path).GetCalls() if m == method]

    def add_device(self, address, name="Pro Controller", rssi=-55, icon="input-gaming",
                   cls=GAMEPAD_CLASS, pair=PAIR_OK, connect=None, **props):
        """A device as discovery reports it: AddDevice gives a phone, which is
        then updated to what the test wants in one PropertiesChanged."""
        path = self.bluez.AddDevice("hci0", address, name)
        dev = self.mock(path)
        dev.AddProperty(DEVICE, "Bonded", dbus.Boolean(False))
        if pair:
            dev.AddMethod(DEVICE, "Pair", "", "", pair)
        if connect:
            dev.AddMethod(DEVICE, "Connect", "", "", connect)
        dev.AddMethod(TEST_IFACE, "GetAttr", "s", "s", GET_ATTR)
        update = {"Icon": icon, "Class": dbus.UInt32(cls)}
        if icon == "input-gaming":
            update["UUIDs"] = dbus.Array([HID_UUID], signature="s")
        if rssi is not None:
            update["RSSI"] = dbus.Int16(rssi)
        update.update(props)
        dev.UpdateProperties(DEVICE, update)
        return path

    def add_paired_pad(self, address, connected=False, **props):
        """A pad the Pi already has a bond for, as if from a previous boot."""
        path = self.add_device(address, rssi=None, Paired=dbus.Boolean(True), Bonded=dbus.Boolean(True),
                               Trusted=dbus.Boolean(True), **props)
        if connected:
            self.bluez.ConnectDevice("hci0", address)
        return path

    def attr(self, path, name):
        return self.helpers(path).GetAttr(name)

    def call_agent(self, method, device="/", extra=""):
        return self.helpers("/").CallAgent(self.bus_name, method, device, str(extra))

    def agent_reply(self, key, timeout=10.0):
        return wait_until(lambda: str(self.helpers("/").AgentReply(key)), timeout, "agent reply").strip()

    # ── the manager ──
    def start_manager(self, *extra, connect=True):
        self.mgr = ManagerProcess(self.tmp, "bluez", extra)
        if not connect:
            return
        self.client = Client(self.mgr.sock)
        status = wait_until(lambda: (lambda s: s if s["agent"]["default"] and s["adapter"] else None)(
            self.client.cmd("status")), what="agent registration")
        self.bus_name = status["bus_name"]
        return status

    # ── startup ──
    def test_startup_registers_default_agent_and_turns_pairable_on(self):
        status = self.start_manager()
        self.assertEqual(self.calls("/org/bluez", "RegisterAgent"), [[AGENT_PATH, "NoInputNoOutput"]])
        self.assertEqual(self.calls("/org/bluez", "RequestDefaultAgent"), [[AGENT_PATH]])
        wait_until(lambda: self.prop(ADAPTER_PATH, ADAPTER, "Pairable"), what="Pairable")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discoverable"))
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        self.assertTrue(status["bluez"])
        self.assertEqual(self.client.cmd("status")["adapter"]["pairable"], True)

    def test_read_only_changes_nothing_and_rejects_the_agent(self):
        pad = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager("--read-only")
        time.sleep(0.3)
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Pairable"))
        self.assertFalse(self.client.cmd("pair_start")["ok"])
        self.assertFalse(self.client.cmd("forget", address="E4:17:D8:00:00:01")["ok"])
        self.assertEqual(self.agent_reply(self.call_agent("AuthorizeService", pad, HID_UUID)),
                         "error org.bluez.Error.Rejected")
        self.assertEqual(self.client.all("prompt"), [])
        r = self.client.cmd("scan", seconds=0.5)
        self.assertTrue(r["ok"])
        self.assertEqual(self.client.wait("session_done")["result"], "scanned")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_read_only_puts_pairable_back_on_exit(self):
        # Pairable was on before we started, as on the Pi. Unregistering our
        # agent clears it; read-only mode has to leave it as it found it.
        self.mock(ADAPTER_PATH).UpdateProperties(ADAPTER, {"Pairable": dbus.Boolean(True)})
        self.mock("/org/bluez").AddMethod(AGENT_MANAGER, "UnregisterAgent", "o", "", UNREGISTER_CLEARS_PAIRABLE)
        self.start_manager("--read-only")
        self.assertEqual(self.mgr.stop(), 0)
        self.assertEqual(self.calls("/org/bluez", "UnregisterAgent"), [[AGENT_PATH]])
        self.assertTrue(self.prop(ADAPTER_PATH, ADAPTER, "Pairable"))

    def test_stop_leaves_pairable_to_bluez(self):
        # Outside read-only mode, Pairable going off as the agent goes is
        # BlueZ's call; the manager mustn't turn it back on on its way out.
        self.mock("/org/bluez").AddMethod(AGENT_MANAGER, "UnregisterAgent", "o", "", UNREGISTER_CLEARS_PAIRABLE)
        self.start_manager()
        wait_until(lambda: self.prop(ADAPTER_PATH, ADAPTER, "Pairable"), what="Pairable")
        self.assertEqual(self.mgr.stop(), 0)
        time.sleep(0.3)
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Pairable"))

    # ── pairing ──
    def test_pairs_the_first_gamepad_and_ignores_everything_else(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start", rssi_min=-80)["ok"])
        c.wait("discovering", on=True, transport="bredr")
        self.assertEqual(self.calls(ADAPTER_PATH, "SetDiscoveryFilter"), [[{"Transport": "bredr"}]])

        phone = self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", rssi=-40, icon="phone",
                                cls=0x5a020c, pair=None)
        keyboard = self.add_device("DC:2C:26:00:00:02", "Keyboard", rssi=-40, icon="input-keyboard",
                                   cls=KEYBOARD_CLASS)
        weak = self.add_device("E4:17:D8:00:00:03", "Next door's pad", rssi=-92)
        c.wait("found", address="DC:2C:26:00:00:02", verdict="not_gamepad")
        c.wait("found", address="E4:17:D8:00:00:03", verdict="weak_signal")
        pad = self.add_device("E4:17:D8:00:00:04", rssi=-52)

        found = c.wait("found", address="E4:17:D8:00:00:04", verdict="candidate")
        self.assertEqual(found["class"], "0x002508")
        self.assertEqual(found["rssi"], -52)
        c.wait("discovering", on=False)
        c.wait("pairing", address="E4:17:D8:00:00:04")
        self.assertTrue(c.wait("paired", address="E4:17:D8:00:00:04")["bonded"])
        c.wait("connected", address="E4:17:D8:00:00:04")
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", "E4:17:D8:00:00:04"))
        verdicts = {f["address"]: f["verdict"] for f in done["found"]}
        self.assertEqual(verdicts, {"5C:F9:38:00:00:01": "not_gamepad", "DC:2C:26:00:00:02": "not_gamepad",
                                    "E4:17:D8:00:00:03": "weak_signal", "E4:17:D8:00:00:04": "candidate"})

        for other in (phone, keyboard, weak):
            self.assertEqual(self.calls(other, "Pair"), [], other)
        self.assertEqual(len(self.calls(pad, "Pair")), 1)
        self.assertEqual(self.attr(pad, "discovering_at_pair"), "False")
        self.assertTrue(self.prop(pad, DEVICE, "Trusted"))
        self.assertEqual(len(self.calls(pad, "Connect")), 1)
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        pads = c.cmd("list")["pads"]
        self.assertEqual([(p["address"], p["bonded"], p["trusted"], p["connected"]) for p in pads],
                         [("E4:17:D8:00:00:04", True, True, True)])

    def test_auto_transport_and_rssi_floor_from_the_command(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start", transport="auto", rssi_min=-60)["ok"])
        c.wait("discovering", on=True, transport="auto")
        self.assertEqual(self.calls(ADAPTER_PATH, "SetDiscoveryFilter"), [[{"Transport": "auto"}]])
        self.add_device("E4:17:D8:00:00:01", rssi=-70)
        c.wait("found", address="E4:17:D8:00:00:01", verdict="weak_signal")
        # The pad is carried closer: its next reading is above the floor.
        self.mock("/org/bluez/hci0/dev_E4_17_D8_00_00_01").UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-50)})
        c.wait("found", address="E4:17:D8:00:00:01", verdict="candidate")
        self.assertEqual(c.wait("session_done")["result"], "paired")

    def test_bonded_pad_that_is_asleep_is_not_found(self):
        # Objects BlueZ already has don't count until discovery reports them.
        self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        c.cmd("pair_start", timeout=1)
        self.assertEqual(c.wait("session_done")["result"], "timeout")
        self.assertEqual(c.all("found"), [])
        self.assertEqual(self.calls("/org/bluez/hci0/dev_E4_17_D8_00_00_01", "Pair"), [])

    def test_repair_after_already_exists(self):
        # The Pi still holds a bond for this pad, but the pad was paired to a
        # Switch since and is now in pairing mode again.
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.mock(path).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-50)})  # inquiry finds it
        c.wait("pairing", address="E4:17:D8:00:00:01")
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="repair")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[path]])
        c.wait("discovering", on=True)
        # BlueZ forgot the device with its bond; discovery finds it afresh.
        self.add_device("E4:17:D8:00:00:01", rssi=-50)
        c.wait("pairing", address="E4:17:D8:00:00:01")
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", "E4:17:D8:00:00:01"))
        self.assertTrue(self.prop(path, DEVICE, "Bonded"))
        self.assertTrue(self.prop(path, DEVICE, "Trusted"))
        self.assertEqual(c.all("failed"), [])

    def test_already_exists_twice_gives_up(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        # BlueZ keeps saying it holds a bond, even for the rediscovered pad.
        always = pair_error("org.bluez.Error.AlreadyExists")
        bonded = {"Paired": dbus.Boolean(True), "Bonded": dbus.Boolean(True)}
        self.add_device("E4:17:D8:00:00:01", rssi=-50, pair=always, **bonded)
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="repair")
        c.wait("discovering", on=True)
        self.add_device("E4:17:D8:00:00:01", rssi=-50, pair=always, **bonded)
        self.assertEqual(c.wait("failed")["reason"], "already_exists")
        self.assertEqual(c.wait("session_done")["result"], "already_exists")

    def test_pair_error_fails_the_session(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", pair=pair_error("org.bluez.Error.AuthenticationFailed"))
        failed = c.wait("failed")
        self.assertEqual((failed["reason"], failed["error"], failed["address"]),
                         ("pair_failed", "org.bluez.Error.AuthenticationFailed", "E4:17:D8:00:00:01"))
        self.assertEqual(c.wait("session_done")["result"], "pair_failed")
        self.assertFalse(self.prop(pad, DEVICE, "Trusted"))
        self.assertEqual(self.calls(pad, "Connect"), [])
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

    def test_paired_but_not_bonded_is_removed(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", pair=PAIR_NOT_BONDED)
        self.assertEqual(c.wait("failed")["reason"], "not_bonded")
        self.assertEqual(c.wait("session_done")["result"], "not_bonded")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[pad]])
        self.assertEqual(c.all("paired"), [])
        self.assertEqual(c.all("forgotten"), [])

    def test_not_bonded_is_reported_even_if_removing_fails(self):
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "RemoveDevice", "o", "", pair_error("org.bluez.Error.Failed"))
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.add_device("E4:17:D8:00:00:01", pair=PAIR_NOT_BONDED)
        self.assertEqual(c.wait("failed")["reason"], "not_bonded")
        self.assertEqual(c.wait("session_done")["result"], "not_bonded")

    def test_connect_is_retried(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", connect=connect_flaky(2))
        c.wait("connected", address="E4:17:D8:00:00:01")
        self.assertEqual(c.wait("session_done")["result"], "paired")
        self.assertEqual(len(self.calls(pad, "Connect")), 3)

    def test_connect_gives_up(self):
        self.start_manager("--connect-attempts", "3")
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        pad = self.add_device("E4:17:D8:00:00:01", connect=connect_flaky(99))
        c.wait("paired")
        failed = c.wait("failed")
        self.assertEqual((failed["reason"], failed["error"]), ("connect_failed", "org.bluez.Error.Failed"))
        self.assertEqual(c.wait("session_done")["result"], "connect_failed")
        self.assertEqual(len(self.calls(pad, "Connect")), 3)
        self.assertTrue(self.prop(pad, DEVICE, "Trusted"))  # it may still connect by itself

    def test_timeout_and_cancel_stop_discovery(self):
        self.start_manager()
        c = self.client
        c.cmd("pair_start", timeout=0.5)
        self.assertEqual(c.wait("failed")["reason"], "timeout")
        self.assertEqual(c.wait("session_done")["result"], "timeout")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("failed")["reason"], "canceled")
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), 2)
        self.assertFalse(c.cmd("pair_cancel")["ok"])

    def test_cancel_while_discovery_starts_still_stops_it(self):
        # The user backs out of pairing at once. BlueZ starts discovery
        # anyway, and it would run as long as the manager does.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StartDiscovery", "", "", SLOW_START_DISCOVERY)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start")["ok"])
        time.sleep(0.3)  # the filter is set; StartDiscovery hasn't answered yet
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        wait_until(lambda: not self.prop(ADAPTER_PATH, ADAPTER, "Discovering"), what="discovery stopped")
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), 1)

    def test_cancel_before_the_session_runs(self):
        # Both commands in one read, so the cancel lands before the session's
        # task has taken its first step.
        self.start_manager()
        c = self.client
        c.sock.sendall(b'{"cmd": "pair_start"}\n{"cmd": "pair_cancel"}\n')
        self.assertTrue(c.replies.get(timeout=5)["ok"])
        self.assertTrue(c.replies.get(timeout=5)["ok"])
        self.assertEqual(c.wait("session_done")["result"], "canceled")
        self.assertEqual(self.calls(ADAPTER_PATH, "StartDiscovery"), [])
        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("discovering", on=True)

    def test_cancel_during_cleanup_still_ends_the_session(self):
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StopDiscovery", "", "", SLOW_STOP_DISCOVERY)
        self.start_manager()
        c = self.client
        c.cmd("pair_start", timeout=0.3)
        self.assertEqual(c.wait("failed")["reason"], "timeout")
        # The session is stopping discovery now, and the user backs out.
        self.assertTrue(c.cmd("pair_cancel")["ok"])
        self.assertEqual(c.wait("session_done")["result"], "timeout")
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))
        self.assertTrue(c.cmd("pair_start")["ok"])

    def test_rssi_min_must_be_a_number(self):
        self.start_manager()
        self.assertFalse(self.client.cmd("pair_start", rssi_min="-70")["ok"])
        self.assertIsNone(self.client.cmd("status")["session"])

    def test_one_session_at_a_time(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("pair_start")["ok"])
        r = c.cmd("scan")
        self.assertFalse(r["ok"])
        self.assertEqual(r["session"]["mode"], "pair")

    def test_scan_reports_everything_and_pairs_nothing(self):
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("scan", seconds=1.5, transport="auto")["ok"])
        c.wait("discovering", on=True, transport="auto")
        self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", rssi=-71, icon="phone", cls=0x5a020c,
                        pair=None)
        pad = self.add_device("E4:17:D8:00:00:02", rssi=-58)
        self.mock(pad).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-49)})
        done = c.wait("session_done")
        self.assertEqual(done["result"], "scanned")
        self.assertEqual([(f["address"], f["rssi_max"], f["verdict"]) for f in done["found"]],
                         [("E4:17:D8:00:00:02", -49, "candidate"), ("5C:F9:38:00:00:01", -71, "not_gamepad")])
        self.assertEqual(self.calls(pad, "Pair"), [])
        # Every reading is in the event log for the RSSI-by-room question.
        with open(os.path.join(self.tmp, "bt-events.jsonl")) as f:
            log = [json.loads(line) for line in f]
        readings = [r["rssi"] for r in log if r["kind"] == "rssi" and r["address"] == "E4:17:D8:00:00:02"]
        self.assertEqual(readings[-2:], [-58, -49])

    # ── the agent and prompts ──
    def test_authorize_service_prompt_accepted_trusts_the_pad(self):
        # A DualShock 4 plugged in by cable: BlueZ's sixaxis plugin asks the
        # agent about a temporary, untrusted device.
        self.start_manager()
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        p = c.wait("prompt", request="authorize_service")
        self.assertEqual((p["address"], p["name"], p["uuid"], p["timeout"]),
                         ("1C:A0:B8:00:00:01", "Wireless Controller", HID_UUID, 2.0))
        self.assertTrue(c.cmd("answer", id=p["id"], accept=True)["ok"])
        self.assertEqual(self.agent_reply(key), "ok")
        self.assertEqual(c.wait("prompt_closed", id=p["id"])["result"], "accepted")
        wait_until(lambda: self.prop(ds4, DEVICE, "Trusted"), what="Trusted")
        self.assertFalse(c.cmd("answer", id=p["id"], accept=True)["ok"])

    def test_cable_ds4_announced_after_the_request_is_still_trusted(self):
        # BlueZ can ask the agent about a DS4 it just created before its
        # InterfacesAdded reaches the manager.
        self.start_manager()
        c = self.client
        key = self.call_agent("AuthorizeService", "/org/bluez/hci0/dev_1C_A0_B8_00_00_01", HID_UUID)
        time.sleep(0.2)
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        p = c.wait("prompt", request="authorize_service")
        self.assertEqual(p["name"], "Wireless Controller")
        c.cmd("answer", id=p["id"], accept=True)
        self.assertEqual(self.agent_reply(key), "ok")
        wait_until(lambda: self.prop(ds4, DEVICE, "Trusted"), what="Trusted")

    def test_prompt_survives_the_client_reconnecting(self):
        self.start_manager("--prompt-timeout", "10")
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        first = self.client.wait("prompt")
        # The supervisor restarts while the prompt is up.
        self.client.close()
        self.client = Client(self.mgr.sock)
        p = self.client.wait("prompt", id=first["id"])
        self.assertEqual((p["address"], p["name"], p["uuid"]), ("1C:A0:B8:00:00:01", "Wireless Controller", HID_UUID))
        self.assertLessEqual(p["timeout"], 10)
        self.assertTrue(self.client.cmd("answer", id=p["id"], accept=True)["ok"])
        self.assertEqual(self.agent_reply(key), "ok")
        wait_until(lambda: self.prop(ds4, DEVICE, "Trusted"), what="Trusted")

    def test_prompt_rejected(self):
        self.start_manager()
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        p = c.wait("prompt")
        c.cmd("answer", id=p["id"], accept=False)
        self.assertEqual(self.agent_reply(key), "error org.bluez.Error.Rejected")
        self.assertEqual(c.wait("prompt_closed")["result"], "rejected")
        time.sleep(0.2)
        self.assertFalse(self.prop(ds4, DEVICE, "Trusted"))

    def test_unanswered_prompt_times_out_and_rejects(self):
        self.start_manager()
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        t0 = time.monotonic()
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        c.wait("prompt")
        self.assertEqual(self.agent_reply(key), "error org.bluez.Error.Rejected")
        self.assertGreaterEqual(time.monotonic() - t0, 1.9)
        self.assertEqual(c.wait("prompt_closed")["result"], "timeout")
        self.assertFalse(self.prop(ds4, DEVICE, "Trusted"))

    def test_bluez_cancel_closes_the_prompt(self):
        self.start_manager("--prompt-timeout", "10")
        c = self.client
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        key = self.call_agent("AuthorizeService", ds4, HID_UUID)
        c.wait("prompt")
        self.assertEqual(self.agent_reply(self.call_agent("Cancel")), "ok")
        self.assertEqual(c.wait("prompt_closed")["result"], "canceled")
        self.assertEqual(self.agent_reply(key), "error org.bluez.Error.Rejected")

    def test_repair_confirmation_is_a_prompt(self):
        # JustWorksRepairing=confirm: BlueZ asks RequestAuthorization when a
        # pad it holds a bond for pairs again on its own.
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        key = self.call_agent("RequestAuthorization", path)
        p = c.wait("prompt", request="authorization", address="E4:17:D8:00:00:01")
        c.cmd("answer", id=p["id"], accept=True)
        self.assertEqual(self.agent_reply(key), "ok")

    def test_agent_accepts_for_the_pad_being_paired(self):
        status = self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        path = "/org/bluez/hci0/dev_E4_17_D8_00_00_01"
        self.add_device("E4:17:D8:00:00:01", pair=pair_asking_agent(status["bus_name"], path))
        self.assertEqual(c.wait("session_done")["result"], "paired")
        self.assertEqual(self.attr(path, "agent_said"), "ok")
        self.assertEqual(c.all("prompt"), [])

    def test_agent_refuses_pins_and_strangers(self):
        self.start_manager()
        c = self.client
        pad = self.add_device("E4:17:D8:00:00:01", rssi=None)
        # No PIN outside our own pairing.
        self.assertEqual(self.agent_reply(self.call_agent("RequestPinCode", pad)), "error org.bluez.Error.Rejected")
        self.assertEqual(self.agent_reply(self.call_agent("RequestPasskey", pad)), "error org.bluez.Error.Rejected")
        # Only bluetoothd may use the agent.
        with self.assertRaises(dbus.exceptions.DBusException) as e:
            self.dbus_con.call_blocking(self.bus_name, AGENT_PATH, "org.bluez.Agent1", "AuthorizeService",
                                        "os", [dbus.ObjectPath(pad), HID_UUID])
        self.assertEqual(e.exception.get_dbus_name(), "org.bluez.Error.Rejected")
        # With nobody connected to ask, reject at once rather than time out.
        c.close()
        self.client = None
        time.sleep(0.2)
        t0 = time.monotonic()
        self.assertEqual(self.agent_reply(self.call_agent("AuthorizeService", pad, HID_UUID)),
                         "error org.bluez.Error.Rejected")
        self.assertLess(time.monotonic() - t0, 1.5)

    # ── paired pads ──
    def test_list_and_battery(self):
        path = self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.mock(path).AddProperties("org.bluez.Battery1", {"Percentage": dbus.Byte(80)})
        self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", icon="phone", pair=None)
        self.start_manager()
        self.assertEqual(self.client.cmd("list")["pads"], [{
            "address": "E4:17:D8:00:00:01", "name": "Pro Controller", "icon": "input-gaming",
            "connected": True, "paired": True, "bonded": True, "trusted": True, "battery": 80}])
        # Connected at startup isn't news.
        self.assertEqual(self.client.all("connected"), [])

    def test_connect_and_disconnect_events(self):
        self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        self.bluez.ConnectDevice("hci0", "E4:17:D8:00:00:01")
        c.wait("connected", address="E4:17:D8:00:00:01", name="Pro Controller")
        self.bluez.DisconnectDevice("hci0", "E4:17:D8:00:00:01")
        c.wait("disconnected", address="E4:17:D8:00:00:01")

    def test_forget(self):
        path = self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("forget", address="e4:17:d8:00:00:01")["ok"])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[path]])
        c.wait("disconnected", address="E4:17:D8:00:00:01")
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="forget")
        self.assertEqual(c.cmd("list")["pads"], [])
        self.assertEqual(len(c.all("forgotten")), 1)
        self.assertFalse(c.cmd("forget", address="E4:17:D8:00:00:01")["ok"])

    def test_forget_a_pad_slow_to_disconnect_is_forgotten_once(self):
        self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "RemoveDevice", "o", "", SLOW_REMOVE_DEVICE)
        self.start_manager()
        c = self.client
        self.assertTrue(c.cmd("forget", address="E4:17:D8:00:00:01")["ok"])
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="forget")
        time.sleep(0.3)
        self.assertEqual([e["reason"] for e in c.all("forgotten")], ["forget"])

    def test_pad_dropping_its_own_bond_is_forgotten(self):
        # A virtual cable unplug from the pad makes BlueZ drop the bond.
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        self.mock(path).UpdateProperties(DEVICE, {"Paired": dbus.Boolean(False), "Bonded": dbus.Boolean(False)})
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="unpaired")

    def test_removed_by_someone_else_is_forgotten(self):
        path = self.add_paired_pad("E4:17:D8:00:00:01")
        self.start_manager()
        c = self.client
        dbus.Interface(self.dbus_con.get_object("org.bluez", ADAPTER_PATH), ADAPTER).RemoveDevice(path)
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="removed")

    # ── bluetoothd restarts ──
    def test_bluetoothd_restart(self):
        self.add_paired_pad("E4:17:D8:00:00:01", connected=True)
        self.start_manager()
        c = self.client
        c.cmd("pair_start")
        c.wait("discovering", on=True)
        self.stop_bluez()
        c.wait("bluez", up=False)
        c.wait("disconnected", address="E4:17:D8:00:00:01")
        self.assertEqual(c.wait("session_done")["result"], "bluez_gone")
        self.assertFalse(c.cmd("pair_start")["ok"])

        self.start_bluez()
        c.wait("bluez", up=True)
        wait_until(lambda: c.cmd("status")["agent"]["default"], what="agent re-registered")
        self.assertEqual(self.calls("/org/bluez", "RegisterAgent"), [[AGENT_PATH, "NoInputNoOutput"]])
        wait_until(lambda: self.prop(ADAPTER_PATH, ADAPTER, "Pairable"), what="Pairable again")
        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("discovering", on=True)

    def test_sigterm_unregisters_the_agent(self):
        self.start_manager()
        self.client.cmd("pair_start")
        self.client.wait("discovering", on=True)
        self.assertEqual(self.mgr.stop(), 0)
        self.assertEqual(self.calls("/org/bluez", "UnregisterAgent"), [[AGENT_PATH]])
        self.assertFalse(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))


class FakeBackendTest(unittest.TestCase):
    """The fake backend the launcher is built against on the Mac."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmbt-")
        self.mgr = ManagerProcess(self.tmp, "fake", ["--connect-delay", "0.1"])
        self.client = Client(self.mgr.sock)

    def tearDown(self):
        self.client.close()
        self.mgr.stop()
        if os.environ.get("CMBT_VERBOSE"):
            with open(self.mgr.log_path) as f:
                print(f.read())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pair_forget_and_fake_events(self):
        c = self.client
        status = wait_until(lambda: c.cmd("status"))
        self.assertEqual((status["backend"], status["adapter"]["pairable"]), ("fake", True))
        self.assertEqual([p["address"] for p in c.cmd("list")["pads"]], ["E4:17:D8:00:00:01"])

        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("found", verdict="not_gamepad")
        new = c.wait("found", verdict="candidate")["address"]
        c.wait("paired", address=new)
        c.wait("connected", address=new)
        self.assertEqual(c.wait("session_done")["result"], "paired")
        self.assertEqual(len(c.cmd("list")["pads"]), 2)

        self.assertTrue(c.cmd("fake", op="disconnect", address=new)["ok"])
        c.wait("disconnected", address=new)
        self.assertTrue(c.cmd("fake", op="connect", address=new)["ok"])
        c.wait("connected", address=new)
        self.assertTrue(c.cmd("forget", address=new)["ok"])
        c.wait("forgotten", address=new, reason="forget")
        c.cmd("fake", op="unplug", address="E4:17:D8:00:00:01")
        c.wait("forgotten", address="E4:17:D8:00:00:01", reason="unpaired")

        c.cmd("fake", op="authorize", address="1C:A0:B8:00:00:01")
        p = c.wait("prompt", request="authorize_service")
        c.cmd("answer", id=p["id"], accept=True)
        c.wait("connected", address="1C:A0:B8:00:00:01")
        ds4 = [p for p in c.cmd("list")["pads"] if p["address"] == "1C:A0:B8:00:00:01"]
        self.assertTrue(ds4[0]["trusted"])

    def test_fake_pair_failure(self):
        c = self.client
        c.cmd("fake", op="advertise", address="E4:17:D8:00:09:01", after=0.2,
              pair_error="org.bluez.Error.AuthenticationFailed")
        c.cmd("pair_start")
        failed = c.wait("failed")
        self.assertEqual((failed["reason"], failed["error"]), ("pair_failed", "org.bluez.Error.AuthenticationFailed"))
        self.assertEqual(c.wait("session_done")["result"], "pair_failed")


if __name__ == "__main__":
    unittest.main()
