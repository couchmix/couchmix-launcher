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


class FakeService:
    """The supervisor or couchmix-input as couchmix-bt sees them: a
    JSON-lines socket that answers status with a state, and sends every
    client what the test says (state changes, presses). Closing it is the
    service going away."""

    def __init__(self, path, state="idle"):
        self.path = path
        self.state = state
        self.conns = []
        self.lock = threading.Lock()
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with self.lock:
                self.conns.append(c)
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        try:
            for line in c.makefile("rb"):
                if json.loads(line).get("cmd") == "status":
                    self.send(c, {"reply_to": "status", "ok": True, "state": self.state})
        except (OSError, ValueError):
            pass

    def send(self, c, msg):
        try:
            c.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    def broadcast(self, msg):
        with self.lock:
            conns = list(self.conns)
        for c in conns:
            self.send(c, msg)

    def set_state(self, state):
        self.state = state
        self.broadcast({"event": "state", "state": state, "cart": None, "game": None})

    def pads(self, keys):
        """couchmix-input's list of the pads it has."""
        self.broadcast({"event": "pads", "t": time.monotonic(),
                        "pads": [{"key": k, "slot": i, "name": "Pro Controller"} for i, k in enumerate(keys)]})

    def press(self, key, action="confirm"):
        """A press as couchmix-input sends it."""
        self.broadcast({"event": "press", "t": time.monotonic(), "action": action, "slot": 1, "key": key,
                        "repeat": False, "via": "button"})

    def wait_client(self, timeout=10.0):
        wait_until(lambda: self.conns, timeout, f"a client on {self.path}")

    def close(self):
        self.srv.close()
        with self.lock:
            conns, self.conns = self.conns, []
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass


class ManagerProcess:
    def __init__(self, tmp, backend, extra):
        self.sock = os.path.join(tmp, "bt.sock")
        self.log_path = os.path.join(tmp, "manager.log")
        # The supervisor and couchmix-input are in tmp, where a test that
        # wants them puts a FakeService; with none, the watch never runs.
        self.sup_sock = os.path.join(tmp, "sup.sock")
        self.input_sock = os.path.join(tmp, "input.sock")
        cmd = [sys.executable, BT, "--backend", backend, "--socket", self.sock, "--results", tmp,
               "--prompt-timeout", "2", "--connect-delay", "0.1", "--bonded-wait", "0.5",
               "--pair-window", "10", "--supervisor-socket", self.sup_sock,
               "--input-socket", self.input_sock, *extra]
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

# Pair for a pad that takes a while to bond.
SLOW_PAIR = "time.sleep(1.5)\n" + PAIR_OK

# StopDiscovery as BlueZ answers it while a StartDiscovery's reply is pending.
STOP_BUSY_TWICE = """
self.stop_tries = getattr(self, "stop_tries", 0) + 1
if self.stop_tries <= 2:
    raise dbus.exceptions.DBusException("Operation already in progress", name="org.bluez.Error.InProgress")
self.UpdateProperties("org.bluez.Adapter1", {"Discovering": dbus.Boolean(False)})
"""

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
        self.services = []
        self.start_bluez()

    def tearDown(self):
        if self.client:
            self.client.close()
        if self.mgr:
            self.mgr.stop()
        for svc in self.services:
            svc.close()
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

    # ── the watch: pairing on its own while the launcher is idle ──
    # Short everything: 2 s bursts, 0.3 s between, a 2 s window to keep a
    # pad and a 3 s cooldown after dropping one.
    WATCH = ("--auto-burst", "2", "--auto-pause", "0.3", "--keep-window", "2", "--drop-cooldown", "3")
    PAD = "E4:17:D8:00:00:07"
    PAD_KEY = "e4:17:d8:00:00:07"  # its key in couchmix-input: the input node's uniq

    def service(self, name, state="idle"):
        svc = FakeService(os.path.join(self.tmp, name), state)
        self.services.append(svc)
        return svc

    def start_watch(self, *extra, state="idle", input=True):
        """The manager with a supervisor in state, and couchmix-input unless
        input is False."""
        self.sup = self.service("sup.sock", state)
        self.inp = self.service("input.sock") if input else None
        status = self.start_manager(*self.WATCH, *extra)
        self.sup.wait_client()
        if self.inp:
            self.inp.wait_client()
        return status

    def discovering(self):
        return bool(self.prop(ADAPTER_PATH, ADAPTER, "Discovering"))

    def discovery_calls(self):
        return [m for _, m, _ in self.mock(ADAPTER_PATH).GetCalls() if m in ("StartDiscovery", "StopDiscovery")]

    def watch(self):
        return self.client.cmd("status")["auto_pair"]

    def advertise(self, pads, until, timeout=10.0, what="condition"):
        """Pads in pairing mode answer every inquiry: while discovery runs,
        report each one's RSSI ({path: rssi}) every 0.2 s, until until()."""
        deadline = time.monotonic() + timeout
        while True:
            v = until()
            if v:
                return v
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out waiting for {what}")
            if self.discovering():
                for path, rssi in pads.items():
                    self.mock(path).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(rssi)})
            time.sleep(0.2)

    def auto_pair_pad(self, pair=PAIR_OK, seen=True):
        """A new pad in pairing mode, found and paired by the watch. With
        seen, couchmix-input then lists it, as it does a pad that connects."""
        path = self.add_device(self.PAD, rssi=None, pair=pair)
        self.advertise({path: -60}, lambda: self.client.all("auto_paired"), what="auto_paired")
        if seen and self.inp:
            self.inp.pads(["sim/pad0", self.PAD_KEY])
        return path, self.client.wait("auto_paired", address=self.PAD)

    def event_log(self, kind):
        with open(os.path.join(self.tmp, "bt-events.jsonl")) as f:
            return [r for r in map(json.loads, f) if r["kind"] == kind]

    def test_watch_runs_only_while_idle_and_stops_when_a_game_starts(self):
        self.start_watch("--auto-burst", "30", state="running")
        c = self.client
        time.sleep(1.0)
        self.assertEqual(self.discovery_calls(), [])
        self.assertEqual(self.watch()["watch"], "game")
        self.sup.set_state("idle")
        wait_until(self.discovering, what="a burst")
        self.assertEqual(self.calls(ADAPTER_PATH, "SetDiscoveryFilter"), [[{"Transport": "bredr"}]])
        self.assertEqual(self.watch()["watch"], "burst")
        t0 = time.monotonic()
        self.sup.set_state("launching")
        wait_until(lambda: not self.discovering(), timeout=3, what="the burst to stop")
        self.assertLess(time.monotonic() - t0, 0.5, "a 30 s burst stops as the game starts")
        self.assertEqual(self.discovery_calls(), ["StartDiscovery", "StopDiscovery"])
        for state in ("running", "paused"):
            self.sup.set_state(state)
            time.sleep(0.6)
            self.assertEqual(len(self.discovery_calls()), 2, f"no burst while {state}")
        self.sup.set_state("idle")
        wait_until(self.discovering, what="the watch to resume")
        # The supervisor going away is as good as a game: we can't tell.
        self.sup.close()
        wait_until(lambda: not self.discovering(), timeout=3, what="the burst to stop")
        self.assertEqual(self.watch()["watch"], "no_supervisor")
        # The pairing screen's events aren't sent for the watch's bursts.
        self.assertEqual(c.all("discovering") + c.all("found") + c.all("session_done") + c.all("failed"), [])

    def test_bursts_and_pauses(self):
        self.start_watch("--auto-burst", "0.6", "--auto-pause", "0.8")
        # The mock's call log has whole seconds: time the flips here.
        flips, was = [], False
        deadline = time.monotonic() + 10
        while len(flips) < 5 and time.monotonic() < deadline:
            now = self.discovering()
            if now != was:
                flips.append(time.monotonic())
                was = now
            time.sleep(0.03)
        self.assertEqual(len(flips), 5, "three bursts")
        for i in (0, 2):
            self.assertAlmostEqual(flips[i + 1] - flips[i], 0.6, delta=0.3)  # a burst
        for i in (1, 3):
            self.assertAlmostEqual(flips[i + 1] - flips[i], 0.8, delta=0.3)  # a pause
        self.assertEqual(self.discovery_calls()[:5], ["StartDiscovery", "StopDiscovery"] * 2 + ["StartDiscovery"])
        self.assertGreaterEqual(self.watch()["bursts"], 3)

    def test_only_gamepads_above_its_floor_that_nobody_owns(self):
        self.start_watch("--keep-window", "30")
        c = self.client
        phone = self.add_device("5C:F9:38:00:00:01", "Neighbour's phone", rssi=None, icon="phone",
                                cls=0x5a020c, pair=None)
        keyboard = self.add_device("DC:2C:26:00:00:02", "Keyboard", rssi=None, icon="input-keyboard",
                                   cls=KEYBOARD_CLASS)
        # Above pairing's -80 floor but below the watch's -70: nobody chose this one.
        weak = self.add_device("E4:17:D8:00:00:03", "Next door's pad", rssi=None)
        owned = self.add_paired_pad("E4:17:D8:00:00:04")  # in pairing mode again: a person re-pairs it
        busy = self.add_device("E4:17:D8:00:00:05", rssi=None, Connected=dbus.Boolean(True))
        trusted = self.add_device("E4:17:D8:00:00:06", rssi=None, Trusted=dbus.Boolean(True))
        pad = self.add_device(self.PAD, rssi=None)
        others = {phone: -40, keyboard: -40, weak: -75, owned: -50, busy: -50, trusted: -50}
        self.advertise({**others, pad: -65}, lambda: c.all("auto_paired"), what="auto_paired")
        e = c.wait("auto_paired")
        self.assertEqual((e["address"], e["name"], e["seconds"]), (self.PAD, "Pro Controller", 30))
        self.assertAlmostEqual(e["keep_by"] - time.monotonic(), 30, delta=3)
        for path in others:
            self.assertEqual(self.calls(path, "Pair"), [], path)
        self.assertEqual(len(self.calls(pad, "Pair")), 1)
        self.assertEqual(self.attr(pad, "discovering_at_pair"), "False")
        self.assertTrue(self.prop(pad, DEVICE, "Trusted"))
        self.assertEqual(len(self.calls(pad, "Connect")), 1)
        self.assertTrue(c.all("connected", address=self.PAD))
        w = self.watch()
        self.assertEqual(([p["address"] for p in w["pending"]], w["watch"]), ([self.PAD], "waiting_for_keep"))
        verdicts = {r["address"]: r["verdict"] for r in self.event_log("auto_found")}
        self.assertEqual(verdicts, {"E4:17:D8:00:00:03": "weak_signal", "E4:17:D8:00:00:04": "known",
                                    "E4:17:D8:00:00:05": "connected", "E4:17:D8:00:00:06": "known",
                                    self.PAD: "candidate"})
        self.assertEqual(c.all("found"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_kept_by_a_press_on_the_new_pad(self):
        self.start_watch("--keep-window", "30")
        c = self.client
        pad, _ = self.auto_pair_pad()
        self.inp.press(self.PAD_KEY, action="back")  # B on it isn't A
        self.inp.press("ab:cd:ef:00:00:01")  # A on another pad isn't on it
        time.sleep(0.4)
        self.assertEqual(c.all("auto_pair_kept"), [])
        self.inp.press(self.PAD_KEY)
        self.assertEqual(c.wait("auto_pair_kept", address=self.PAD)["why"], "pressed")
        self.assertEqual(self.watch()["pending"], [])
        # Kept means kept: still paired, and later bursts leave it alone.
        n = len(self.calls(ADAPTER_PATH, "StartDiscovery"))
        self.advertise({pad: -60}, lambda: len(self.calls(ADAPTER_PATH, "StartDiscovery")) >= n + 2,
                       what="two more bursts")
        self.assertEqual(len(self.calls(pad, "Pair")), 1)
        self.assertEqual(len(c.all("auto_paired")), 1)
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])
        self.assertTrue(self.prop(pad, DEVICE, "Paired"))

    def test_dropped_when_nobody_presses_a_then_left_alone(self):
        self.start_watch()
        c = self.client
        pad, e = self.auto_pair_pad()
        d = c.wait("auto_pair_dropped", address=self.PAD, timeout=6)
        self.assertEqual((d["reason"], d["cooldown"]), ("timeout", 3))
        self.assertGreaterEqual(time.monotonic(), e["keep_by"] - 0.1)
        self.assertTrue(c.all("forgotten", address=self.PAD, reason="dropped"))
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[pad]])
        self.assertEqual(self.watch()["cooldown"][0]["address"], self.PAD)
        # The neighbour puts it in pairing mode again; BlueZ forgot it, so
        # discovery finds it afresh. The watch leaves it alone a while...
        pad = self.add_device(self.PAD, rssi=None)
        t = time.monotonic()
        self.advertise({pad: -60}, lambda: time.monotonic() - t > 1.8, what="a while")
        self.assertEqual(self.calls(pad, "Pair"), [])
        self.assertEqual(len(c.all("auto_paired")), 1)
        # ...then it's fair game again.
        self.advertise({pad: -60}, lambda: len(c.all("auto_paired")) == 2, timeout=8, what="a second auto_paired")

    def test_pairing_by_hand_works_during_the_cooldown(self):
        self.start_watch("--drop-cooldown", "600")
        c = self.client
        self.auto_pair_pad()
        c.wait("auto_pair_dropped", address=self.PAD, timeout=6)
        pad = self.add_device(self.PAD, rssi=None)
        self.assertTrue(c.cmd("pair_start")["ok"])
        c.wait("discovering", on=True)
        self.mock(pad).UpdateProperties(DEVICE, {"RSSI": dbus.Int16(-60)})
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", self.PAD))
        self.assertEqual(self.watch()["cooldown"], [])
        self.assertEqual(len(c.all("auto_paired")), 1)

    def test_b_on_the_pop_up_drops_it_at_once(self):
        self.start_watch("--keep-window", "30")
        c = self.client
        pad, _ = self.auto_pair_pad()
        self.assertTrue(c.cmd("auto_pair_drop", address=self.PAD_KEY)["ok"])
        self.assertEqual(c.wait("auto_pair_dropped", address=self.PAD)["reason"], "dismissed")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[pad]])
        self.assertFalse(c.cmd("auto_pair_drop", address=self.PAD)["ok"])
        self.inp.press(self.PAD_KEY)  # too late
        time.sleep(0.3)
        self.assertEqual(c.all("auto_pair_kept"), [])
        self.assertEqual(self.watch()["cooldown"][0]["why"], "dismissed")

    def test_forgetting_a_waiting_pad(self):
        self.start_watch()
        c = self.client
        pad, _ = self.auto_pair_pad()
        self.assertTrue(c.cmd("forget", address=self.PAD)["ok"])
        c.wait("forgotten", address=self.PAD, reason="forget")
        self.assertEqual(c.wait("auto_pair_dropped", address=self.PAD)["reason"], "forgotten")
        time.sleep(2.5)  # past the window: nothing more to drop
        self.assertEqual(len(c.all("auto_pair_dropped")), 1)
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[pad]])

    def test_a_manual_session_pauses_the_watch(self):
        self.start_watch("--auto-burst", "30")
        c = self.client
        wait_until(self.discovering, what="a burst")
        self.assertTrue(c.cmd("pair_start", timeout=4)["ok"])
        c.wait("discovering", on=True)
        # The burst's StopDiscovery lands before the session's StartDiscovery:
        # both are our one D-Bus client's, so the other order would stop the
        # session's discovery.
        self.assertEqual(self.discovery_calls(), ["StartDiscovery", "StopDiscovery", "StartDiscovery"])
        self.assertEqual(self.watch()["watch"], "session")
        self.add_device(self.PAD, rssi=-60)
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", self.PAD))
        self.assertEqual(c.all("auto_paired"), [], "the pairing screen's pad, not the watch's")
        self.assertEqual(self.watch()["pending"], [])
        wait_until(lambda: len(self.discovery_calls()) >= 5, what="the watch to resume")

    def test_pair_start_during_the_watchs_pair_takes_that_pad(self):
        # Pairing opened (the power button, say) just as the watch began
        # pairing a pad: the session waits for it, then takes it. Searching
        # on would never find it (it's connected now), and B to leave the
        # pairing screen would go to its pop-up and drop it.
        self.start_watch("--keep-window", "30")
        c = self.client
        pad = self.add_device(self.PAD, rssi=None, pair=SLOW_PAIR)
        self.advertise({pad: -60}, lambda: self.watch()["watch"] == "pairing", what="the watch pairing")
        self.assertTrue(c.cmd("pair_start", timeout=3)["ok"])
        self.assertEqual(c.cmd("status")["session"]["state"], "waiting")
        done = c.wait("session_done")
        self.assertEqual((done["result"], done["address"]), ("paired", self.PAD))
        self.assertTrue(c.all("paired", address=self.PAD, auto=True))
        self.assertEqual([e["why"] for e in c.all("auto_pair_kept", address=self.PAD)], ["manual"])
        self.assertEqual(self.attr(pad, "discovering_at_pair"), "False")
        self.assertEqual(c.all("discovering"), [], "the session needed no discovery of its own")
        time.sleep(0.5)
        self.assertEqual(self.watch()["pending"], [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_pair_start_doesnt_wait_out_connect_retries(self):
        # The pad is bonded and trusted by then, so it can connect itself.
        self.start_watch("--keep-window", "30", "--connect-delay", "2")
        c = self.client
        pad = self.add_device(self.PAD, rssi=None, connect=connect_flaky(99))
        self.advertise({pad: -60}, lambda: self.watch()["watch"] == "connecting", what="the watch connecting")
        t0 = time.monotonic()
        self.assertTrue(c.cmd("pair_start", timeout=3)["ok"])
        done = c.wait("session_done", timeout=3)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual((done["result"], done["address"]), ("paired", self.PAD))
        self.assertLess(len(self.calls(pad, "Connect")), 3)
        self.assertTrue(self.prop(pad, DEVICE, "Trusted"))

    def test_a_game_starting_mid_pair_lets_it_finish_and_holds_the_window(self):
        self.start_watch()
        c = self.client
        pad = self.add_device(self.PAD, rssi=None, pair=SLOW_PAIR)
        self.advertise({pad: -60}, lambda: self.watch()["watch"] == "pairing", what="the watch pairing")
        self.sup.set_state("launching")
        self.sup.set_state("running")
        wait_until(lambda: self.watch()["pending"], what="the pad waiting to be kept")
        time.sleep(3.0)  # past the 2 s window: it doesn't run during the game
        self.assertEqual(c.all("auto_paired"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StartDiscovery")), 1)
        self.sup.set_state("idle")
        e = c.wait("auto_paired", address=self.PAD)
        self.assertGreater(e["keep_by"], time.monotonic() + 1)
        self.inp.press(self.PAD_KEY)
        self.assertEqual(c.wait("auto_pair_kept", address=self.PAD)["why"], "pressed")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_the_window_holds_while_a_game_runs_and_starts_over(self):
        self.start_watch()
        c = self.client
        _, first = self.auto_pair_pad()
        self.sup.set_state("launching")
        self.sup.set_state("running")
        time.sleep(2.5)
        self.sup.set_state("paused")
        time.sleep(0.5)
        self.assertEqual(c.all("auto_pair_dropped"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])
        self.sup.set_state("idle")
        again = c.wait("auto_paired", address=self.PAD)
        self.assertGreater(again["keep_by"], first["keep_by"] + 2.5)
        self.assertEqual(c.wait("auto_pair_dropped", timeout=5)["reason"], "timeout")

    def test_a_prompt_stops_a_burst_and_holds_the_window(self):
        self.start_watch("--auto-burst", "30", "--prompt-timeout", "10")
        c = self.client
        wait_until(self.discovering, what="a burst")
        ds4 = self.add_device("1C:A0:B8:00:00:01", "Wireless Controller", rssi=None, pair=None)
        self.call_agent("AuthorizeService", ds4, HID_UUID)
        p = c.wait("prompt")
        wait_until(lambda: not self.discovering(), timeout=3, what="the burst to stop")
        self.assertEqual(self.watch()["watch"], "prompt")
        time.sleep(0.5)
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StartDiscovery")), 1)
        c.cmd("answer", id=p["id"], accept=False)
        wait_until(self.discovering, what="the watch to resume")

    def test_couchmix_input_unreachable_keeps_the_pad(self):
        self.start_watch(input=False)
        c = self.client
        pad, _ = self.auto_pair_pad()
        self.assertEqual(c.wait("auto_pair_kept", address=self.PAD)["why"], "no_input")
        time.sleep(2.5)  # past the window
        self.assertEqual(c.all("auto_pair_dropped"), [])
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])
        self.assertTrue(self.prop(pad, DEVICE, "Paired"))

    def test_couchmix_input_going_away_keeps_the_pad(self):
        self.start_watch("--keep-window", "30")
        c = self.client
        self.auto_pair_pad()
        self.inp.close()
        self.assertEqual(c.wait("auto_pair_kept", address=self.PAD)["why"], "no_input")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])

    def test_a_pad_couchmix_input_never_lists_is_kept(self):
        # Connected, but no input node under its address (a clone whose
        # driver reports another MAC): A on it could never reach us.
        self.start_watch()
        c = self.client
        pad, _ = self.auto_pair_pad(seen=False)
        self.inp.pads(["sim/pad0", "11:22:33:44:55:66"])
        self.assertEqual(c.wait("auto_pair_kept", address=self.PAD, timeout=5)["why"], "unseen")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])
        self.assertEqual(self.event_log("guard_unseen")[0]["input_keys"], ["11:22:33:44:55:66", "sim/pad0"])

    def test_a_drop_while_bluetoothd_is_away_waits_for_it(self):
        # With bluetoothd gone we know of no devices at all, but the pad's
        # bond is on disk: "dropped" then would leave it bonded for good.
        self.start_watch("--keep-window", "30")
        c = self.client
        self.auto_pair_pad()
        self.stop_bluez()
        c.wait("bluez", up=False)
        self.assertTrue(c.cmd("auto_pair_drop", address=self.PAD)["ok"])
        time.sleep(1.0)
        self.assertEqual(c.all("auto_pair_dropped"), [])
        self.assertEqual([p["address"] for p in self.watch()["pending"]], [self.PAD])
        self.start_bluez()
        path = self.add_paired_pad(self.PAD)  # bluetoothd loads its bond again
        self.assertEqual(c.wait("auto_pair_dropped", address=self.PAD, timeout=10)["reason"], "dismissed")
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [[path]])

    def test_stop_discovery_refused_mid_start_is_tried_again(self):
        # BlueZ answers StopDiscovery with InProgress while our StartDiscovery
        # is still being answered; a burst cut short then must not leave
        # discovery running through the game.
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StopDiscovery", "", "", STOP_BUSY_TWICE)
        self.start_watch("--auto-burst", "30")
        wait_until(self.discovering, what="a burst")
        self.sup.set_state("launching")
        wait_until(lambda: not self.discovering(), timeout=3, what="discovery to stop")
        self.assertEqual(len(self.calls(ADAPTER_PATH, "StopDiscovery")), 3)

    def test_an_adapter_that_wont_discover_stays_quiet(self):
        self.mock(ADAPTER_PATH).AddMethod(ADAPTER, "StartDiscovery", "", "", pair_error("org.bluez.Error.NotReady"))
        self.start_watch("--auto-burst", "0.5", "--auto-pause", "0.2")
        wait_until(lambda: self.watch()["bursts"] >= 4, what="four bursts")
        self.assertEqual(self.calls(ADAPTER_PATH, "StopDiscovery"), [])
        with open(self.mgr.log_path) as f:
            printed = f.read()
        self.assertNotIn("stop_discovery", printed)
        self.assertNotIn("auto_failed", printed)
        self.assertEqual(self.event_log("auto_burst")[0]["result"], "error: org.bluez.Error.NotReady")

    def test_a_restarted_launcher_gets_the_pop_up_back(self):
        self.start_watch("--keep-window", "30")
        _, e = self.auto_pair_pad()
        other = Client(self.mgr.sock)
        try:
            self.assertEqual(other.wait("auto_paired")["keep_by"], e["keep_by"])
        finally:
            other.close()

    def test_a_pad_that_wont_pair_isnt_tried_every_burst(self):
        # AlreadyExists from a pad BlueZ says isn't paired: the watch never
        # removes a bond to pair again. That's for a person to choose.
        self.start_watch("--auto-burst", "0.8")
        c = self.client
        pad = self.add_device(self.PAD, rssi=None, pair=pair_error("org.bluez.Error.AlreadyExists"))
        self.advertise({pad: -60}, lambda: len(self.calls(ADAPTER_PATH, "StartDiscovery")) >= 4,
                       what="three more bursts")
        self.assertEqual(len(self.calls(pad, "Pair")), 1)
        self.assertEqual(self.calls(ADAPTER_PATH, "RemoveDevice"), [])
        self.assertEqual(c.all("auto_paired") + c.all("failed") + c.all("forgotten"), [])
        self.assertEqual(self.watch()["cooldown"][0]["why"], "pair_failed")
        self.assertEqual(self.event_log("auto_failed")[0]["error"], "org.bluez.Error.AlreadyExists")

    def test_runtime_toggle(self):
        self.start_watch("--no-auto-pair", "--auto-burst", "30")
        c = self.client
        self.assertEqual((self.watch()["on"], self.watch()["watch"]), (False, "off"))
        time.sleep(0.8)
        self.assertEqual(self.discovery_calls(), [])
        r = c.cmd("auto_pair", on=True)
        self.assertTrue(r["ok"] and r["auto_pair"]["on"])
        wait_until(self.discovering, what="a burst")
        t0 = time.monotonic()
        self.assertTrue(c.cmd("auto_pair", on=False)["ok"])
        wait_until(lambda: not self.discovering(), timeout=3, what="the burst to stop")
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(self.watch()["watch"], "off")
        self.assertFalse(c.cmd("auto_pair", on="yes")["ok"])
        self.assertFalse(c.cmd("auto_pair")["auto_pair"]["on"])

    def test_read_only_has_no_watch(self):
        self.sup = self.service("sup.sock")
        self.start_manager("--read-only", *self.WATCH)
        c = self.client
        time.sleep(1.0)
        self.assertEqual(self.discovery_calls(), [])
        self.assertEqual(self.watch()["watch"], "read_only")
        self.assertFalse(c.cmd("auto_pair", on=True)["ok"])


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


class FakeWatchTest(unittest.TestCase):
    """The watch against the fake backend, as the sim runs it: a pad
    advertised with the fake command is paired, and A on it (a press from
    couchmix-input) keeps it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmbt-")
        self.sup = FakeService(os.path.join(self.tmp, "sup.sock"))
        self.inp = FakeService(os.path.join(self.tmp, "input.sock"))
        self.mgr = ManagerProcess(self.tmp, "fake", ["--connect-delay", "0.1", "--auto-burst", "1",
                                                     "--auto-pause", "0.2", "--keep-window", "5"])
        self.client = Client(self.mgr.sock)
        self.inp.wait_client()

    def tearDown(self):
        self.client.close()
        self.mgr.stop()
        self.sup.close()
        self.inp.close()
        if os.environ.get("CMBT_VERBOSE"):
            with open(self.mgr.log_path) as f:
                print(f.read())
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_an_advertised_pad_is_paired_then_kept_or_dismissed(self):
        c = self.client
        wait_until(lambda: c.cmd("status")["auto_pair"]["bursts"] >= 2, what="two bursts")
        self.assertEqual(c.all("auto_paired"), [], "a burst isn't the pairing screen: no pad of its own")
        c.cmd("fake", op="advertise", address="E4:17:D8:00:03:01", name="Pro Controller", after=0.2)
        self.assertEqual(c.wait("auto_paired", address="E4:17:D8:00:03:01")["seconds"], 5)
        self.inp.press("e4:17:d8:00:03:01")
        self.assertEqual(c.wait("auto_pair_kept", address="E4:17:D8:00:03:01")["why"], "pressed")
        self.assertIn("E4:17:D8:00:03:01", [p["address"] for p in c.cmd("list")["pads"]])

        c.cmd("fake", op="advertise", address="E4:17:D8:00:03:02", name="Neighbour's pad", after=0.2)
        c.wait("auto_paired", address="E4:17:D8:00:03:02")
        self.assertTrue(c.cmd("auto_pair_drop", address="E4:17:D8:00:03:02")["ok"])
        self.assertEqual(c.wait("auto_pair_dropped", address="E4:17:D8:00:03:02")["reason"], "dismissed")
        self.assertNotIn("E4:17:D8:00:03:02", [p["address"] for p in c.cmd("list")["pads"]])

        # A pad that leaves pairing mode before a burst hears it stays unpaired.
        c.cmd("fake", op="advertise", address="E4:17:D8:00:03:03", after=0.8)
        self.assertEqual(c.cmd("fake", op="unadvertise", address="E4:17:D8:00:03:03")["stopped"], 1)
        time.sleep(1.5)
        self.assertEqual(len(c.all("auto_paired")), 2)


class LogFile(unittest.TestCase):
    def test_bt_events_jsonl_rotates_by_size(self):
        sys.path.insert(0, HERE)
        import couchmix_bt
        tmp = tempfile.mkdtemp(prefix="logrot-")
        path = os.path.join(tmp, "bt-events.jsonl")
        log = couchmix_bt.EventLog(path, max_bytes=600)
        for i in range(100):
            log.write_line(json.dumps({"t": i, "kind": "x", "pad": "p" * 20}) + "\n")
        log.close()
        with open(path) as f:
            now = [json.loads(line) for line in f]
        with open(path + ".1") as f:
            before = [json.loads(line) for line in f]
        self.assertLessEqual(os.path.getsize(path), 600)
        self.assertLessEqual(os.path.getsize(path + ".1"), 600)
        self.assertEqual(now[-1]["t"], 99)
        self.assertEqual(before[-1]["t"] + 1, now[0]["t"], "no line lost at the rotation")
        # Opened again, it counts what's there.
        log = couchmix_bt.EventLog(path, max_bytes=600)
        log.write_line(json.dumps({"t": 100, "kind": "x", "pad": "p" * 400}) + "\n")
        log.close()
        self.assertLessEqual(os.path.getsize(path), 600)


if __name__ == "__main__":
    unittest.main()
