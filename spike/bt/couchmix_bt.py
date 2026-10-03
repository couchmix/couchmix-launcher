#!/usr/bin/env python3
"""Spike Bluetooth manager for Couchmix milestone 002.

Pairs controllers with no keyboard, forgets them, and passes BlueZ's
authorization requests on as yes/no prompts. Runs as the couchmix-bt user
service and keeps a NoInputNoOutput agent registered as the default for its
whole life, because the adapter only keeps bonds while an agent is registered
(or Pairable is on). Talks to the launcher over a Unix socket using one JSON
object per line, like the supervisor does.

It also pairs on its own, the way a Switch notices a pad in pairing mode.
It follows the supervisor's state (its socket, like couchmix-input) and,
while the launcher is in front with no game launching, running or paused, no
pair or scan session and no prompt open, runs discovery in bursts
(--auto-burst seconds, then --auto-pause). A gamepad that isn't paired,
bonded, trusted or connected, heard during the burst at --auto-rssi-min or
stronger, is paired as pair_start would pair it. A game starting, a session
or a prompt stops a burst at once; a pair already under way finishes. Then
the neighbour guard: the new pad stays only if someone presses A on it
within --keep-window seconds (couchmix-input's press events carry each pad's
key, its MAC lowercased), else it's removed and left alone for
--drop-cooldown seconds. The window only runs while the launcher is in front
with no prompt over it, and a fresh one starts each time it comes back. If
couchmix-input can't be reached, the pad is kept: nothing could have heard
the press. One pad at a time: no burst runs while one is waiting.

Commands (client -> manager):
  {"cmd": "status"}
  {"cmd": "list"}                      paired pads
  {"cmd": "pair_start", "transport": "bredr|auto|le", "rssi_min": -80, "timeout": 60}
                                       pair the first gamepad discovery finds
  {"cmd": "scan", "seconds": 20, "transport": ...}
                                       discovery only: report what's around, pair nothing
  {"cmd": "pair_cancel"}               stop a pair or scan session
  {"cmd": "forget", "address": "E4:17:D8:C5:97:08"}
  {"cmd": "answer", "id": 3, "accept": true}
                                       answer a prompt
  {"cmd": "auto_pair", "on": true|false}
                                       turn the background watch on or off
                                       (without "on": just report it)
  {"cmd": "auto_pair_drop", "address": ...}
                                       drop a pad waiting to be kept now (B on
                                       the launcher's pop-up)
  {"cmd": "fake", "op": ...}           fake backend only, see FakeBackend.fake

Events (manager -> every client):
  {"event": "discovering", "session": 1, "on": true, "transport": "bredr"}
  {"event": "found", "session": 1, "address": ..., "name": ..., "icon": ...,
   "class": "0x002508", "rssi": -52, "paired": false,
   "verdict": "candidate|not_gamepad|weak_signal|connected"}
  {"event": "pairing", "session": 1, "address": ..., "name": ..., "rssi": ...}
  {"event": "paired", "session": 1, "address": ..., "name": ..., "bonded": true}
      with "auto": true when the session opened while the watch was
      pairing a pad: the session takes that pad (auto_pair_kept, why manual)
  {"event": "failed", "session": 1, "reason": ..., "address": ..., "error": ..., "detail": ...}
  {"event": "session_done", "session": 1, "mode": "pair|scan", "result": ..., "address": ..., "found": [...]}
  {"event": "connected" | "disconnected", "address": ..., "name": ..., "icon": ...}
  {"event": "forgotten", "address": ..., "name": ...,
   "reason": "forget|repair|unpaired|removed|dropped"}
  {"event": "prompt", "id": 3, "request": "authorize_service|authorization|confirmation",
   "address": ..., "name": ..., "icon": ..., "uuid": ..., "passkey": ..., "timeout": 30}
  {"event": "prompt_closed", "id": 3, "result": "accepted|rejected|timeout|canceled"}
  {"event": "bluez", "up": true}
  {"event": "auto_paired", "address": ..., "name": ..., "keep_by": <monotonic>, "seconds": 30}
      the watch paired a pad; press A on it by keep_by to keep it. Sent
      again, with a new keep_by, whenever the window starts over.
  {"event": "auto_pair_kept", "address": ..., "name": ...,
   "why": "pressed|no_input|unseen|manual|drop_failed|error"}
      unseen: connected, but couchmix-input never listed it under its
      address, so a press on it couldn't have reached us
  {"event": "auto_pair_dropped", "address": ..., "name": ...,
   "reason": "timeout|dismissed|forgotten|removed|unpaired", "cooldown": 600}
      every auto_pair_kept or auto_pair_dropped follows an auto_paired

The watch's bursts send no discovering, found or session_done events: those
are the pairing screen's. They go to the event log (auto_burst, auto_found,
auto_pairing, auto_failed), along with the guard's decisions.

A client that connects while a prompt is open gets that prompt event too,
with the time left as its timeout, so a restarted supervisor can answer it.
Likewise auto_paired for a pad whose window is running.

Every pair or scan session ends with exactly one session_done. Its result is
"paired" on success, "scanned" for a scan, or the failure reason (timeout,
canceled, pair_failed, already_exists, not_bonded, connect_failed, bluez_gone,
error), which a failed event explains first.

Everything is also appended to <results>/bt-events.jsonl (8 MB, then it
becomes bt-events.jsonl.1 and a new one starts) with a
CLOCK_MONOTONIC timestamp, the clock the supervisor and launcher log in,
including every RSSI reading discovery reports.

--backend fake runs without BlueZ or D-Bus (the Mac, the Docker sim), and
--read-only runs against a real adapter without pairing, trusting,
connecting or removing anything: discovery and the agent only, and the agent
rejects every request. Registering the agent still makes BlueZ turn Pairable
on while it runs and off when it exits, so on exit it puts Pairable back the
way it found it.
"""

import argparse
import asyncio
import json
import os
import signal
import socket
import sys
import time

LOG_MAX = 8 << 20  # bt-events.jsonl rotates to bt-events.jsonl.1 past this
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
BATTERY = "org.bluez.Battery1"
AGENT_MANAGER = "org.bluez.AgentManager1"
AGENT = "org.bluez.Agent1"
PROPS = "org.freedesktop.DBus.Properties"
OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
AGENT_PATH = "/couchmix/bt/agent"

GAMEPAD_ICON = "input-gaming"
HID_UUID = "00001124-0000-1000-8000-00805f9b34fb"
TRANSPORTS = ("bredr", "auto", "le")
REJECTED = "org.bluez.Error.Rejected"

RETRY_S = 0.5  # reconnect to the supervisor and couchmix-input this often
LINE_LIMIT = 16 << 20  # the supervisor's longest line (a game page) fits
AUTO_FAIL_RETRY_S = 60.0  # a pad the watch failed to pair is left alone this long
DROP_ATTEMPTS = 3
ADAPTER_SETTLE_S = 3.0  # an adapter just (re)appeared may still be announcing its pads
STOP_TRIES = 30  # StopDiscovery, 0.1 s apart, while BlueZ says a start is in progress
BLOCKED_RECHECK_S = 5.0  # a blocked watch looks again this often, in case nothing woke it
# The watch runs around the clock: these go to the event log, not journald.
QUIET = ("rssi", "auto_found", "auto_burst")


class BtError(Exception):
    """An error reply from BlueZ, e.g. org.bluez.Error.AlreadyExists."""

    def __init__(self, name, text=""):
        super().__init__(f"{name}: {text}" if text else name)
        self.name = name
        self.text = text

    @property
    def short(self):
        return self.name.rsplit(".", 1)[-1]


class SessionFailed(Exception):
    def __init__(self, reason, address=None, error=None, detail=None):
        super().__init__(reason)
        self.reason = reason
        self.address = address
        self.error = error
        self.detail = detail


def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass


class JsonLog:
    """JSON lines appended to path, kept bounded: once it passes max_bytes
    it becomes path.1 (replacing the last one) and a new file starts, so it
    never takes more than twice that, and the newest lines are always in
    path. Every service's log follows the same rule (the supervisor's
    JsonLog); each has its own copy, as each is deployed on its own."""

    def __init__(self, path, max_bytes=LOG_MAX):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.max_bytes = path, max_bytes
        self.f = open(path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size

    def write_line(self, line):
        """One line, newline included. json.dumps writes ASCII, so its
        length is its size."""
        if self.size and self.size + len(line) > self.max_bytes:
            self.f.close()
            try:
                os.replace(self.path, self.path + ".1")
            except OSError:
                pass
            self.f = open(self.path, "a", buffering=1)
            self.size = os.fstat(self.f.fileno()).st_size
        self.f.write(line)
        self.size += len(line)

    def close(self):
        self.f.close()


class EventLog(JsonLog):
    def write(self, kind, **fields):
        rec = {"t": time.monotonic(), "kind": kind, **fields}
        self.write_line(json.dumps(rec) + "\n")
        return rec


class Device:
    """One org.bluez.Device1 object, as plain Python values."""

    def __init__(self, path, props):
        self.path = path
        self.props = props
        self.battery = None  # org.bluez.Battery1 Percentage, when BlueZ has one

    address = property(lambda self: str(self.props.get("Address", "")).upper())
    name = property(lambda self: self.props.get("Alias") or self.props.get("Name") or self.address)
    icon = property(lambda self: self.props.get("Icon"))
    rssi = property(lambda self: self.props.get("RSSI"))
    paired = property(lambda self: bool(self.props.get("Paired")))
    bonded = property(lambda self: bool(self.props.get("Bonded")))
    trusted = property(lambda self: bool(self.props.get("Trusted")))
    connected = property(lambda self: bool(self.props.get("Connected")))
    # Someone has a relationship with it: the watch never touches these.
    known = property(lambda self: self.paired or self.bonded or self.trusted)

    @property
    def cls(self):
        c = self.props.get("Class")
        return None if c is None else f"0x{c:06x}"

    def summary(self):
        return {"address": self.address, "name": self.name, "icon": self.icon,
                "connected": self.connected, "paired": self.paired, "bonded": self.bonded,
                "trusted": self.trusted, "battery": self.battery}


def address_from_path(path):
    """/org/bluez/hci0/dev_E4_17_D8_C5_97_08 -> E4:17:D8:C5:97:08"""
    leaf = path.rsplit("/", 1)[-1]
    return leaf[4:].replace("_", ":").upper() if leaf.startswith("dev_") else ""


# ─── BlueZ backend ────────────────────────────────────────────────────────

class BluezBackend:
    """bluetoothd over the system bus, with dbus-fast's asyncio API.

    Uses raw messages rather than proxy objects so nothing depends on
    introspection (python-dbusmock's is incomplete), and a raw handler for the
    agent so it can check that the caller is bluetoothd."""

    name = "bluez"

    def __init__(self, args):
        self.args = args
        self.core = None
        self.bus = None
        self.owner = None          # unique bus name of bluetoothd, None while it's down
        self.adapter_path = None
        self.adapter = {}
        self.devices = {}          # address -> Device
        self.paths = {}            # object path -> address
        self.agent_registered = False
        self.agent_default = False
        self.generation = 0        # bumped on every bluetoothd (re)start
        self.adapter_at = 0.0      # when the adapter last appeared
        self.stopping = False
        self.pairable_at_start = None  # --read-only puts it back on exit

    # ── plumbing ──
    async def call(self, path, iface, member, sig="", body=(), dest=BLUEZ, timeout=None):
        from dbus_fast import Message, MessageType
        msg = Message(destination=dest, path=path, interface=iface, member=member,
                      signature=sig, body=list(body))
        reply = await asyncio.wait_for(self.bus.call(msg), timeout or self.args.dbus_timeout)
        if reply.message_type == MessageType.ERROR:
            raise BtError(reply.error_name, reply.body[0] if reply.body else "")
        return reply.body

    async def set_prop(self, path, iface, name, sig, value):
        from dbus_fast import Variant
        await self.call(path, PROPS, "Set", "ssv", [iface, name, Variant(sig, value)])

    @staticmethod
    def unwrap(props):
        return {k: getattr(v, "value", v) for k, v in props.items()}

    async def start(self, core):
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus
        self.core = core
        self.bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=False).connect()
        self.bus.add_message_handler(self.on_message)
        for rule in (
            f"type='signal',sender='{BLUEZ}',interface='{OBJECT_MANAGER}'",
            f"type='signal',sender='{BLUEZ}',interface='{PROPS}',member='PropertiesChanged'",
            "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
            f"member='NameOwnerChanged',arg0='{BLUEZ}'",
        ):
            await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch", "s", [rule],
                            dest="org.freedesktop.DBus")
        try:
            (owner,) = await self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                                       "s", [BLUEZ], dest="org.freedesktop.DBus")
        except BtError:
            owner = None
            core.log("bluez_wait", detail="bluetoothd isn't on the bus yet")
        if owner:
            self.owner = owner
            self.core.spawn(self.bluez_up(), "bluez_up")

    async def stop(self):
        # Unregistering the last agent turns Pairable off (below); don't turn
        # it back on on our way out.
        self.stopping = True
        if self.owner and self.agent_registered:
            try:
                await self.call("/org/bluez", AGENT_MANAGER, "UnregisterAgent", "o", [AGENT_PATH], timeout=2)
            except (BtError, asyncio.TimeoutError):
                pass
            else:
                if self.args.read_only:
                    await self.restore_pairable()
        if self.bus:
            self.bus.disconnect()

    async def restore_pairable(self):
        """--read-only promises to leave the adapter as it found it. But with
        AlwaysPairable off (the default), BlueZ makes the adapter bondable
        while any agent is registered and clears that when the last one goes.
        So if Pairable was on before we started, unregistering our agent
        turns it off, and we turn it back on. If it was off, it ends off."""
        if self.pairable_at_start is not True or not self.adapter_path:
            return
        deadline = time.monotonic() + 1.0
        while self.adapter.get("Pairable") is not False and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if self.adapter.get("Pairable") is False:
            try:
                await self.set_prop(self.adapter_path, ADAPTER, "Pairable", "b", True)
                self.core.log("adapter_restored", name="Pairable", value=True)
            except (BtError, asyncio.TimeoutError) as e:
                self.core.log("adapter_error", name="Pairable", error=getattr(e, "name", "timeout"))

    async def wait_closed(self):
        await self.bus.wait_for_disconnect()

    @property
    def info(self):
        a = self.adapter
        adapter = None
        if self.adapter_path:
            adapter = {"path": self.adapter_path, "address": a.get("Address"), "alias": a.get("Alias"),
                       "powered": a.get("Powered"), "pairable": a.get("Pairable"),
                       "pairable_timeout": a.get("PairableTimeout"),
                       "discoverable": a.get("Discoverable"), "connectable": a.get("Connectable"),
                       "discovering": a.get("Discovering")}
        return {"bluez": self.owner is not None, "adapter": adapter,
                "agent": {"path": AGENT_PATH, "registered": self.agent_registered,
                          "default": self.agent_default},
                "bus_name": self.bus.unique_name if self.bus else None}

    @property
    def ready(self):
        return self.owner is not None and self.adapter_path is not None

    # ── bluetoothd coming and going ──
    async def bluez_up(self):
        """bluetoothd just appeared (or was there at start). It can own its
        name a moment before its objects answer, so keep trying until it
        does or goes away again."""
        self.generation += 1
        gen = self.generation
        delay = 0.2
        while gen == self.generation:
            try:
                await self.load(gen)
                return
            except (BtError, asyncio.TimeoutError) as e:
                self.core.log("bluez_not_ready", error=getattr(e, "name", "timeout"), retry_in=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5.0)

    async def load(self, gen):
        (objects,) = await self.call("/", OBJECT_MANAGER, "GetManagedObjects")
        if gen != self.generation:
            return
        self.adapter_path, self.adapter = None, {}
        self.devices, self.paths = {}, {}
        for path in sorted(objects):
            ifaces = objects[path]
            if ADAPTER in ifaces and self.adapter_path is None and self.wanted_adapter(path):
                self.adapter_path, self.adapter = path, self.unwrap(ifaces[ADAPTER])
        for path, ifaces in objects.items():
            if DEVICE in ifaces and self.adapter_path and path.startswith(self.adapter_path + "/"):
                dev = Device(path, self.unwrap(ifaces[DEVICE]))
                if BATTERY in ifaces:
                    dev.battery = self.unwrap(ifaces[BATTERY]).get("Percentage")
                self.devices[dev.address] = dev
                self.paths[path] = dev.address
        if self.pairable_at_start is None and self.adapter_path:
            self.pairable_at_start = self.adapter.get("Pairable")  # before our agent changes it
        if self.adapter_path:
            self.adapter_at = time.monotonic()
        await self.register_agent()
        if self.adapter_path:
            await self.setup_adapter()
        else:
            self.core.log("no_adapter", detail="waiting for an adapter to appear")
        self.core.on_bluez(True)

    def bluez_down(self):
        self.generation += 1
        self.owner = None
        self.agent_registered = self.agent_default = False
        self.adapter_path, self.adapter = None, {}
        self.devices, self.paths = {}, {}
        self.core.on_bluez(False)

    def wanted_adapter(self, path):
        return not self.args.adapter or path.rsplit("/", 1)[-1] == self.args.adapter

    async def register_agent(self):
        try:
            await self.call("/org/bluez", AGENT_MANAGER, "RegisterAgent", "os", [AGENT_PATH, "NoInputNoOutput"])
        except BtError as e:
            if e.short != "AlreadyExists":
                raise
        self.agent_registered = True
        await self.call("/org/bluez", AGENT_MANAGER, "RequestDefaultAgent", "o", [AGENT_PATH])
        self.agent_default = True
        self.core.log("agent_registered", path=AGENT_PATH, default=True)

    async def setup_adapter(self):
        """Powered and Pairable on. Connectable and Discoverable stay as they
        are (off): bonded pads still get in, because the kernel page-scans for
        devices on its accept list."""
        a = self.adapter
        self.core.log("adapter", path=self.adapter_path, **{k: a.get(k) for k in (
            "Address", "Powered", "Pairable", "PairableTimeout", "Discoverable", "Connectable")})
        if self.args.read_only:
            return
        wants = [("Powered", "b", True), ("Pairable", "b", True)]
        # A nonzero timeout turns Pairable back off by itself.
        if a.get("PairableTimeout"):
            wants.append(("PairableTimeout", "u", 0))
        for name, sig, value in wants:
            if a.get(name) != value:
                try:
                    await self.set_prop(self.adapter_path, ADAPTER, name, sig, value)
                    self.core.log("adapter_set", name=name, value=value)
                except BtError as e:
                    self.core.log("adapter_error", name=name, error=e.name, detail=e.text)

    # ── incoming messages ──
    def on_message(self, msg):
        from dbus_fast import Message, MessageType
        if msg.message_type == MessageType.METHOD_CALL:
            if msg.path != AGENT_PATH or msg.interface != AGENT:
                return None
            # Anyone on the bus can call an exported object; only bluetoothd's
            # requests mean anything.
            if not self.owner or msg.sender != self.owner:
                return Message.new_error(msg, REJECTED, "only bluetoothd may call the agent")
            self.core.spawn(self.agent_call(msg), "agent")
            return True
        if msg.message_type == MessageType.SIGNAL:
            try:
                self.on_signal(msg)
            except Exception as e:  # noqa: BLE001 -- keep the bus handler alive
                self.core.log("error", where="signal", member=msg.member, detail=repr(e))
        return None

    def on_signal(self, msg):
        if msg.member == "NameOwnerChanged" and msg.sender == "org.freedesktop.DBus":
            name, _, new = msg.body
            if name != BLUEZ:
                return
            if self.owner:
                self.bluez_down()
            if new:
                self.owner = new
                self.core.spawn(self.bluez_up(), "bluez_up")
            return
        if not self.owner or msg.sender != self.owner:
            return
        if msg.interface == OBJECT_MANAGER and msg.member == "InterfacesAdded":
            path, ifaces = msg.body
            self.added(path, {k: self.unwrap(v) for k, v in ifaces.items()})
        elif msg.interface == OBJECT_MANAGER and msg.member == "InterfacesRemoved":
            self.removed(*msg.body)
        elif msg.interface == PROPS and msg.member == "PropertiesChanged":
            iface, changed, invalidated = msg.body
            self.changed(msg.path, iface, self.unwrap(changed), invalidated)

    def added(self, path, ifaces):
        if ADAPTER in ifaces and self.adapter_path is None and self.wanted_adapter(path):
            self.adapter_path, self.adapter = path, ifaces[ADAPTER]
            self.adapter_at = time.monotonic()
            if self.pairable_at_start is None:
                self.pairable_at_start = self.adapter.get("Pairable")
            self.core.spawn(self.setup_adapter(), "setup_adapter")
            self.core.watch_kick()
        if DEVICE in ifaces and self.adapter_path and path.startswith(self.adapter_path + "/"):
            props = ifaces[DEVICE]
            address = str(props.get("Address", address_from_path(path))).upper()
            dev = self.devices.get(address)
            if dev is None:
                dev = Device(path, props)
                self.devices[address] = dev
                self.paths[path] = address
                self.core.on_device_added(dev)
            else:
                self.changed(path, DEVICE, props, [])
        if BATTERY in ifaces and path in self.paths:
            self.devices[self.paths[path]].battery = ifaces[BATTERY].get("Percentage")

    def removed(self, path, names):
        if DEVICE in names and path in self.paths:
            dev = self.devices.pop(self.paths.pop(path))
            self.core.on_device_removed(dev)
        elif BATTERY in names and path in self.paths:
            self.devices[self.paths[path]].battery = None
        if ADAPTER in names and path == self.adapter_path:
            # Not ready before the callbacks: these pads went with the
            # adapter, and their bonds are still on disk for when it's back.
            gone = list(self.devices.values())
            self.adapter_path, self.adapter = None, {}
            self.devices, self.paths = {}, {}
            for dev in gone:
                self.core.on_device_removed(dev)
            self.core.log("no_adapter", detail="adapter removed")
            self.core.watch_kick()

    def changed(self, path, iface, changed, invalidated):
        if iface == ADAPTER and path == self.adapter_path:
            self.adapter.update(changed)
            for k in invalidated:
                self.adapter.pop(k, None)
            if changed.get("Pairable") is False and not self.args.read_only and not self.stopping:
                self.core.log("adapter_pairable_off", detail="turning it back on")
                self.core.spawn(self.setup_adapter(), "setup_adapter")
        elif iface == DEVICE and path in self.paths:
            dev = self.devices[self.paths[path]]
            before = dict(dev.props)
            dev.props.update(changed)
            for k in invalidated:
                dev.props.pop(k, None)
            self.core.on_device_changed(dev, before, changed, invalidated)
        elif iface == BATTERY and path in self.paths:
            self.devices[self.paths[path]].battery = changed.get("Percentage")

    # ── the agent ──
    async def agent_call(self, msg):
        from dbus_fast import Message
        m, args = msg.member, msg.body
        address = address_from_path(args[0]) if args and isinstance(args[0], str) else None
        reply = Message.new_method_return(msg)
        try:
            if m == "Release":
                self.agent_registered = self.agent_default = False
                self.core.log("agent_released")
            elif m == "Cancel":
                self.core.agent_cancel()
            elif m in ("DisplayPinCode", "DisplayPasskey"):
                # NoInputNoOutput means BlueZ shouldn't ask us to show anything.
                self.core.log("agent_display", method=m, address=address, value=args[1])
            elif m == "AuthorizeService":
                if not await self.core.agent_request("authorize_service", address, uuid=args[1]):
                    reply = Message.new_error(msg, REJECTED, "not authorized")
            elif m == "RequestAuthorization":
                if not await self.core.agent_request("authorization", address):
                    reply = Message.new_error(msg, REJECTED, "not authorized")
            elif m == "RequestConfirmation":
                if not await self.core.agent_request("confirmation", address, passkey=args[1]):
                    reply = Message.new_error(msg, REJECTED, "not confirmed")
            elif m == "RequestPinCode":
                if await self.core.agent_request("pin_code", address):
                    reply = Message.new_method_return(msg, "s", ["0000"])
                else:
                    reply = Message.new_error(msg, REJECTED, "no PIN")
            elif m == "RequestPasskey":
                if await self.core.agent_request("passkey", address):
                    reply = Message.new_method_return(msg, "u", [0])
                else:
                    reply = Message.new_error(msg, REJECTED, "no passkey")
            else:
                reply = Message.new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod", m)
        except Exception as e:  # noqa: BLE001 -- always answer bluetoothd
            self.core.log("error", where="agent", method=m, detail=repr(e))
            reply = Message.new_error(msg, REJECTED, "agent error")
        if self.bus and self.bus.connected:
            self.bus.send(reply)

    # ── operations ──
    def dev_path(self, address):
        dev = self.devices.get(address)
        if dev is None:
            raise BtError("org.bluez.Error.DoesNotExist", f"no device {address}")
        return dev.path

    async def start_discovery(self, transport, mode="pair"):
        # Always with a filter: BlueZ then restarts an inquiry that ends
        # straight away, rather than after its 5 s idle gap, and reports
        # every RSSI change rather than only big ones.
        await self.call(self.adapter_path, ADAPTER, "SetDiscoveryFilter", "a{sv}",
                        [{"Transport": _variant("s", transport)}])
        try:
            await self.call(self.adapter_path, ADAPTER, "StartDiscovery")
        except BtError as e:
            if e.short != "InProgress":
                raise

    async def stop_discovery(self):
        # BlueZ refuses StopDiscovery (InProgress) while our StartDiscovery's
        # reply is still on its way, and discovery would then run on: a burst
        # cut short by a game would inquire all through it. Try again until
        # the start has landed.
        for attempt in range(STOP_TRIES):
            if not self.adapter_path:
                return
            try:
                await self.call(self.adapter_path, ADAPTER, "StopDiscovery")
                return
            except BtError as e:
                if e.short == "InProgress" and attempt < STOP_TRIES - 1:
                    await asyncio.sleep(0.1)
                    continue
                self.core.log("stop_discovery", error=e.name, detail=e.text)
                return

    async def pair(self, address):
        await self.call(self.dev_path(address), DEVICE, "Pair", timeout=self.args.pair_call_timeout)

    async def cancel_pairing(self, address):
        await self.call(self.dev_path(address), DEVICE, "CancelPairing")

    async def get_bonded(self, address):
        """Fresh read of Bonded; None if this BlueZ has no such property."""
        try:
            (v,) = await self.call(self.dev_path(address), PROPS, "Get", "ss", [DEVICE, "Bonded"])
            return bool(v.value)
        except BtError:
            return None

    async def set_trusted(self, address, value):
        await self.set_prop(self.dev_path(address), DEVICE, "Trusted", "b", value)

    async def connect(self, address):
        await self.call(self.dev_path(address), DEVICE, "Connect", timeout=self.args.pair_call_timeout)

    async def remove(self, address):
        await self.call(self.adapter_path, ADAPTER, "RemoveDevice", "o", [self.dev_path(address)])


def _variant(sig, value):
    from dbus_fast import Variant
    return Variant(sig, value)


# ─── Fake backend ─────────────────────────────────────────────────────────

class FakeBackend:
    """No radio, no D-Bus: a pretend adapter for building the launcher's
    screens on the Mac or in the sim. It starts with one paired, connected
    pad. Every discovery finds a neighbour's phone. A pair or scan session
    also finds, after two seconds, a new gamepad in pairing mode, as if the
    player put one in pairing mode when the screen opened; the watch's
    bursts find only pads the fake command advertised. That command adds
    pads and makes them drop, wake, unplug themselves or ask for
    authorization."""

    name = "fake"

    def __init__(self, args):
        self.args = args
        self.core = None
        self.owner = "fake"
        self.adapter_path = "/org/bluez/hci0"
        self.adapter = {"Address": "D8:3A:DD:00:00:01", "Alias": "couchmix", "Powered": True,
                        "Pairable": False, "PairableTimeout": 0, "Discoverable": False,
                        "Connectable": False, "Discovering": False}
        self.devices = {}
        self.discovering = False
        self.advertising = []   # pads waiting to be found by the next discovery
        self.timers = []
        self.seq = 0
        self.adapter_at = 0.0

    ready = property(lambda self: True)

    @property
    def info(self):
        a = self.adapter
        return {"bluez": True, "adapter": {"path": self.adapter_path, "address": a["Address"],
                                           "alias": a["Alias"], "powered": a["Powered"],
                                           "pairable": a["Pairable"], "pairable_timeout": 0,
                                           "discoverable": False, "connectable": False,
                                           "discovering": self.discovering},
                "agent": {"path": AGENT_PATH, "registered": True, "default": True},
                "bus_name": None}

    async def start(self, core):
        self.core = core
        if not self.args.read_only:
            self.adapter["Pairable"] = True
        self.add({"Address": "E4:17:D8:00:00:01", "Name": "Pro Controller", "Icon": GAMEPAD_ICON,
                  "Class": 0x002508, "Paired": True, "Bonded": True, "Trusted": True,
                  "Connected": True})
        core.on_bluez(True)

    async def stop(self):
        for t in self.timers:
            t.cancel()

    async def wait_closed(self):
        await asyncio.Event().wait()

    def add(self, props):
        props.setdefault("Paired", False)
        props.setdefault("Bonded", False)
        props.setdefault("Trusted", False)
        props.setdefault("Connected", False)
        address = props["Address"].upper()
        dev = Device(self.adapter_path + "/dev_" + address.replace(":", "_"), props)
        self.devices[address] = dev
        self.core.on_device_added(dev)
        return dev

    def update(self, dev, **changed):
        before = dict(dev.props)
        invalidated = [k for k, v in changed.items() if v is None]
        for k in invalidated:
            dev.props.pop(k, None)
            del changed[k]
        dev.props.update(changed)
        self.core.on_device_changed(dev, before, changed, invalidated)

    def later(self, delay, fn, *args):
        self.timers.append(asyncio.get_running_loop().call_later(delay, fn, *args))

    def appear(self, pad, advertised=False):
        if not self.discovering:
            return
        if advertised and not any(p is pad for p in self.advertising):
            return  # out of pairing mode (paired, or unadvertised) since this discovery began
        dev = self.devices.get(pad["Address"])
        if dev:
            self.update(dev, RSSI=pad["RSSI"])
        else:
            self.add({k: v for k, v in pad.items() if k[0].isupper()})

    async def start_discovery(self, transport, mode="pair"):
        self.discovering = True
        if not self.advertising and mode != "auto":
            self.seq += 1
            self.advertising.append({"after": 2.0, "Address": f"E4:17:D8:00:01:{self.seq:02X}",
                                     "Name": "Pro Controller", "Icon": GAMEPAD_ICON,
                                     "Class": 0x002508, "RSSI": -55})
        self.later(0.5, self.appear, {"Address": "5C:F9:38:00:00:01", "Name": "Neighbour's phone",
                                      "Icon": "phone", "Class": 0x5a020c, "RSSI": -78})
        for pad in self.advertising:
            self.later(pad.pop("after", 1.0), self.appear, pad, True)

    async def stop_discovery(self):
        self.discovering = False
        for dev in self.devices.values():
            if dev.rssi is not None:
                self.update(dev, RSSI=None)

    async def pair(self, address):
        dev = self.devices[address]
        await asyncio.sleep(1.0)
        pad = next((p for p in self.advertising if p["Address"] == address), {})
        if pad.get("pair_error"):
            self.advertising.remove(pad)
            raise BtError(pad["pair_error"], "fake failure")
        if dev.paired:
            raise BtError("org.bluez.Error.AlreadyExists", "Already Exists")
        if pad:
            self.advertising.remove(pad)  # out of pairing mode once paired
        self.update(dev, Connected=True, Paired=True, Bonded=True)

    async def cancel_pairing(self, address):
        pass

    async def get_bonded(self, address):
        return self.devices[address].bonded

    async def set_trusted(self, address, value):
        self.update(self.devices[address], Trusted=value)

    async def connect(self, address):
        await asyncio.sleep(0.3)
        self.update(self.devices[address], Connected=True)

    async def remove(self, address):
        dev = self.devices.pop(address)
        self.core.on_device_removed(dev)

    async def fake(self, msg):
        """Commands for driving the fake from a test or a terminal:
          advertise  {"address", "name", "icon", "rssi", "after", "pair_error"}
                     a pad in pairing mode: every discovery finds it, after
                     "after" seconds, until it's paired
          unadvertise {"address"}  it leaves pairing mode (no address: all of them)
          disconnect {"address"}   the pad sleeps or leaves
          connect    {"address"}   the pad wakes and reconnects
          unplug     {"address"}   the pad drops its bond (virtual cable unplug)
          authorize  {"address"}   a DualShock 4 plugged in by cable asks to pair
        """
        op = msg.get("op")
        address = str(msg.get("address", "")).upper()
        dev = self.devices.get(address)
        if op == "advertise":
            self.seq += 1
            self.advertising.append({
                "after": float(msg.get("after", 1.0)),
                "Address": address or f"E4:17:D8:00:02:{self.seq:02X}",
                "Name": msg.get("name", "Pro Controller"), "Icon": msg.get("icon", GAMEPAD_ICON),
                "Class": int(msg.get("class", 0x002508)), "RSSI": int(msg.get("rssi", -55)),
                "pair_error": msg.get("pair_error")})
            return {"ok": True}
        if op == "unadvertise":
            before = len(self.advertising)
            self.advertising = [p for p in self.advertising if address and p["Address"] != address]
            return {"ok": True, "stopped": before - len(self.advertising)}
        if op == "authorize":
            if dev is None:
                dev = self.add({"Address": address or "1C:A0:B8:00:00:01", "Name": "Wireless Controller",
                                "Icon": GAMEPAD_ICON, "Class": 0x002508})
            self.core.spawn(self.cable_pair(dev), "cable_pair")
            return {"ok": True}
        if dev is None:
            return {"ok": False, "error": f"no device {address}"}
        if op == "disconnect":
            self.update(dev, Connected=False)
        elif op == "connect":
            self.update(dev, Connected=True)
        elif op == "unplug":
            self.update(dev, Connected=False, Paired=False, Bonded=False)
        else:
            return {"ok": False, "error": f"unknown fake op {op!r}"}
        return {"ok": True}

    async def cable_pair(self, dev):
        if await self.core.agent_request("authorize_service", dev.address, uuid=HID_UUID):
            # A real DS4 bonds when it first connects without the cable.
            await asyncio.sleep(1.0)
            self.update(dev, Paired=True, Bonded=True, Connected=True)


# ─── The manager ──────────────────────────────────────────────────────────

class Session:
    """One pair_start or scan: discovery, then (for pair) one pad. The
    watch's bursts are sessions too, with mode "auto"."""

    def __init__(self, sid, mode, transport, rssi_min, window):
        self.id = sid
        self.mode = mode
        self.transport = transport
        self.rssi_min = rssi_min
        self.window = window
        self.deadline = time.monotonic() + window
        self.state = "starting"
        self.discovering = False
        self.seen = {}           # address -> what discovery reported in this session
        self.candidates = asyncio.Queue()
        self.target = None       # the pad being paired
        self.repaired = set()
        self.task = None
        self.early_cancel = None  # a cancel that came before the task ran
        self.result = None

    def cancel(self, reason=None):
        """End the session early. A task canceled before its first step is
        closed without running its try/finally, and a cancel landing in the
        cleanup skips the rest of it. Either way there'd be no StopDiscovery
        and no session_done, and the session would stay stuck, refusing every
        later pair_start. So a cancel before the task runs is left for
        run_session to find, and one during the cleanup is dropped."""
        if self.state == "starting":
            self.early_cancel = reason or "canceled"
        elif self.task and self.state not in ("stopping", "done"):
            self.task.cancel(reason)

    def describe(self):
        return {"id": self.id, "mode": self.mode, "state": self.state, "transport": self.transport,
                "rssi_min": self.rssi_min, "target": self.target,
                "remaining": max(0.0, round(self.deadline - time.monotonic(), 1))}


class Guard:
    """A pad the watch paired, until it's kept or dropped (Manager.guard_run)."""

    def __init__(self, address, name):
        self.address = address
        self.key = address.lower()  # couchmix-input's key for a Bluetooth pad: the uniq the kernel gives it
        self.name = name
        self.keep_by = None  # the window's deadline while it runs; None while it's held
        self.announced = False  # auto_paired has gone out
        self.outcome = None  # "kept", "dropping", "dropped"
        self.wake = asyncio.Event()
        self.task = None
        self.seen_in_input = False

    def describe(self):
        left = None if self.keep_by is None else max(0.0, round(self.keep_by - time.monotonic(), 1))
        return {"address": self.address, "name": self.name, "keep_by": self.keep_by, "left": left}


class Prompt:
    def __init__(self, pid, kind, address, fields, timeout):
        self.id = pid
        self.kind = kind
        self.address = address
        self.fields = fields
        self.timeout = timeout
        self.deadline = time.monotonic() + timeout
        self.future = asyncio.get_running_loop().create_future()
        self.event = {}  # the prompt event, for clients that connect later


class Manager:
    def __init__(self, args, backend):
        self.args = args
        self.backend = backend
        self.events = EventLog(os.path.join(args.results, "bt-events.jsonl"))
        self.clients = []
        self.session = None
        self.session_seq = 0
        self.prompts = {}
        self.prompt_seq = 0
        self.asking = 0                 # agent requests waiting on a person
        self.announced = set()          # pads we last reported as connected
        self.removing = {}              # address -> our RemoveDevice calls in flight
        self.removed_at = {}            # address -> when our last RemoveDevice returned
        self.tasks = set()
        # The watch.
        self.auto_on = args.auto_pair and not args.read_only
        self.burst = None               # the running burst, a Session with mode "auto"
        self.bursts = 0
        self.watch_next = 0.0           # no burst before this
        self.watch_wake = asyncio.Event()
        self.watch_task = None
        self.guards = {}                # address -> Guard: pads waiting to be kept
        self.cooldown = {}              # address -> (until, why): pads the watch leaves alone
        self.sup_state = None           # the supervisor's, None while we can't reach it
        self.input_up = False           # connected to couchmix-input
        self.input_keys = set()         # the pads it listed last
        self.links = []                 # the supervisor and couchmix-input connection tasks
        self.stopping = False

    # ── output ──
    def spawn(self, coro, where):
        """Run a coroutine in the background, logging what it raises. The
        loop keeps only weak references to tasks, so hold one until it ends."""
        async def run():
            try:
                await coro
            except asyncio.CancelledError:
                pass
            except Exception as e:  # noqa: BLE001
                self.log("error", where=where, detail=repr(e))
        task = asyncio.ensure_future(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def log(self, kind, **fields):
        self.events.write(kind, **fields)
        if kind not in QUIET:
            print(f"couchmix-bt: {kind} {json.dumps(fields)}", flush=True)

    def emit(self, event, **fields):
        self.log("event", event=event, **fields)
        line = (json.dumps({"event": event, **fields}) + "\n").encode()
        for w in list(self.clients):
            self.send(w, line)

    def send(self, writer, line):
        if writer.is_closing():
            if writer in self.clients:
                self.clients.remove(writer)
            return
        writer.write(line)

    # ── backend callbacks ──
    def on_bluez(self, up):
        self.emit("bluez", up=up)
        if up:
            # Pads already connected at start (or after a bluetoothd restart)
            # aren't news.
            self.announced = {d.address for d in self.backend.devices.values() if d.paired and d.connected}
            self.watch_kick()
            return
        for address in sorted(self.announced):
            self.emit("disconnected", address=address)
        self.announced.clear()
        for s in self.sessions():
            s.cancel("bluez_gone")
        self.agent_cancel()
        self.watch_kick()

    def sessions(self):
        """The pair or scan session and the watch's burst. At most one of
        them is discovering: a session waits for the burst to stop."""
        return [s for s in (self.session, self.burst) if s]

    def expected_removal(self, address):
        """Whether we removed this pad ourselves. BlueZ's InterfacesRemoved
        can come before RemoveDevice's reply or just after it, and for a
        connected pad the reply waits for the link to drop, which takes as
        long as a dying link takes. So count the call while it's in flight
        and for a few seconds after it returns."""
        if self.removing.get(address):
            return True
        return time.monotonic() - self.removed_at.get(address, float("-inf")) < 5.0

    def on_device_added(self, dev):
        self.check_connected(dev)
        self.observe(dev, dev.props)

    def on_device_changed(self, dev, before, changed, invalidated):
        if changed.get("Paired") is False and before.get("Paired"):
            if not self.expected_removal(dev.address):
                # A pad that sends a virtual cable unplug makes BlueZ drop
                # its bond, with nobody asking.
                self.emit("forgotten", address=dev.address, name=dev.name, reason="unpaired")
                if dev.address in self.guards:
                    self.guard_gone(self.guards[dev.address], "unpaired")
        self.check_connected(dev)
        self.observe(dev, changed)

    def on_device_removed(self, dev):
        if dev.address in self.announced:
            self.announced.discard(dev.address)
            self.emit("disconnected", address=dev.address, name=dev.name, icon=dev.icon)
        if not self.expected_removal(dev.address):
            if dev.paired:
                self.emit("forgotten", address=dev.address, name=dev.name, reason="removed")
            if dev.address in self.guards and self.backend.ready:
                # Not when the adapter went (not ready): its bond comes back with it.
                self.guard_gone(self.guards[dev.address], "removed")
        for s in self.sessions():
            s.seen.pop(dev.address, None)

    def check_connected(self, dev):
        for s in self.sessions():
            if s.target == dev.address and s.state in ("pairing", "connecting"):
                return  # the session reports its own pad once it's done with it
        up = dev.connected and dev.paired
        if up and dev.address not in self.announced:
            self.announced.add(dev.address)
            self.emit("connected", address=dev.address, name=dev.name, icon=dev.icon)
        elif not dev.connected and dev.address in self.announced:
            self.announced.discard(dev.address)
            self.emit("disconnected", address=dev.address, name=dev.name, icon=dev.icon)

    # ── discovery ──
    def verdict(self, s, dev):
        if dev.connected:
            return "connected"   # already in use, not in pairing mode
        if s.mode == "auto" and dev.known:
            return "known"       # someone paired or trusted it: only a person re-pairs it
        if dev.icon != GAMEPAD_ICON:
            return "not_gamepad"
        rssi = s.seen[dev.address]["rssi"]
        if s.rssi_min is not None and rssi < s.rssi_min:
            return "weak_signal"
        if s.mode == "auto" and self.cooling(dev.address):
            return "cooldown"
        return "candidate"

    def cooling(self, address):
        c = self.cooldown.get(address)
        if c and c[0] <= time.monotonic():
            del self.cooldown[address]
            c = None
        return c is not None

    def observe(self, dev, changed):
        for s in self.sessions():
            if s.discovering:
                self.observe_in(s, dev, changed)

    def observe_in(self, s, dev, changed):
        """Look at a device discovery reported during a session. A device
        counts as found only once it reports an RSSI during this session;
        objects BlueZ already had, like bonded pads that are asleep, don't.
        A burst only logs what it finds, and only gamepads: it runs all day."""
        auto = s.mode == "auto"
        rssi = changed.get("RSSI")
        if rssi is not None:
            seen = s.seen.setdefault(dev.address, {"rssi_max": rssi})
            seen["rssi"] = rssi
            seen["rssi_max"] = max(seen["rssi_max"], rssi)
            if not auto:
                self.log("rssi", session=s.id, address=dev.address, name=dev.name, icon=dev.icon,
                         cls=dev.cls, rssi=rssi)
        seen = s.seen.get(dev.address)
        if seen is None:
            return
        verdict = self.verdict(s, dev)
        if verdict == seen.get("verdict") and dev.name == seen.get("name"):
            return
        seen.update(verdict=verdict, name=dev.name, icon=dev.icon, cls=dev.cls)
        if auto:
            if dev.icon == GAMEPAD_ICON:
                self.log("auto_found", burst=s.id, address=dev.address, name=dev.name, rssi=seen["rssi"],
                         paired=dev.paired, verdict=verdict)
        else:
            self.emit("found", session=s.id, address=dev.address, name=dev.name, icon=dev.icon,
                      **{"class": dev.cls}, rssi=seen["rssi"], paired=dev.paired, verdict=verdict)
        if verdict == "candidate" and s.mode in ("pair", "auto"):
            s.candidates.put_nowait(dev.address)

    async def discover(self, s, on):
        if on == s.discovering:
            return
        # Flip the flag before the call. Results can arrive before
        # StartDiscovery's reply. And if the call fails, times out or is
        # canceled, BlueZ may have started discovery anyway, so the session's
        # cleanup must still send StopDiscovery; discovery is tied to our bus
        # connection and would otherwise run until the service exits.
        # Devices already reporting RSSI from someone else's discovery are
        # judged when their next reading arrives.
        s.discovering = on
        if on:
            try:
                await self.backend.start_discovery(s.transport, s.mode)
            except BtError:
                # An error reply means BlueZ didn't start it. A burst then
                # sends no StopDiscovery, whose own failure would be logged
                # every burst while the adapter is off.
                if s.mode == "auto":
                    s.discovering = False
                raise
        else:
            await self.backend.stop_discovery()
        if s.mode != "auto":  # the pairing screen's events, not the watch's
            self.emit("discovering", session=s.id, on=on, **({"transport": s.transport} if on else {}))

    async def next_candidate(self, s):
        while True:
            remaining = s.deadline - time.monotonic()
            if remaining <= 0:
                raise SessionFailed("timeout", detail=f"no gamepad found in {s.window:g} s")
            try:
                address = await asyncio.wait_for(s.candidates.get(), remaining)
            except asyncio.TimeoutError:
                continue
            dev = self.backend.devices.get(address)
            if dev and address in s.seen and self.verdict(s, dev) == "candidate":
                return dev

    # ── pairing ──
    async def run_session(self, s):
        result = "error"
        try:
            if s.early_cancel:
                raise asyncio.CancelledError(s.early_cancel)
            if self.burst:
                # Both use our one D-Bus client's discovery: the burst's
                # StopDiscovery must land before our StartDiscovery, or it
                # would stop ours. A burst still discovering stops at once
                # (start_session kicked the watch); one pairing a pad
                # finishes first. asyncio.wait, so a pair_cancel meanwhile
                # cancels only us.
                b = self.burst
                s.state = "waiting"
                await asyncio.wait([b.task])
                s.deadline = time.monotonic() + s.window
                g = self.guards.get(b.target) if b.target else None
                if s.mode == "pair" and g and not g.outcome:
                    # The burst paired a pad just as pairing opened: almost
                    # surely the one this session is for (the power button
                    # pressed after putting it in pairing mode, or the first
                    # boot's pairing screen). It's connected now, so
                    # discovery would never offer it again, and the pop-up's
                    # B would be the screen's Back: it's this session's
                    # pad, kept as one paired by hand.
                    s.target, s.state = g.address, "connected"
                    self.guard_keep(g, "manual")
                    dev = self.backend.devices.get(g.address)
                    self.emit("paired", session=s.id, address=g.address, name=g.name,
                              bonded=dev.bonded if dev else None, auto=True)
                    result = "paired"
                    return
            if s.mode == "scan":
                s.state = "discovering"
                await self.discover(s, True)
                await asyncio.sleep(max(0.0, s.deadline - time.monotonic()))
                result = "scanned"
            else:
                result = await self.pair_flow(s)
        except SessionFailed as e:
            result = e.reason
            self.emit("failed", session=s.id, reason=e.reason, address=e.address, error=e.error,
                      detail=e.detail)
        except asyncio.CancelledError as e:
            result = (e.args[0] if e.args else None) or "canceled"
            self.emit("failed", session=s.id, reason=result, address=s.target)
        except BtError as e:
            self.emit("failed", session=s.id, reason="error", address=s.target, error=e.name, detail=e.text)
        except Exception as e:  # noqa: BLE001 -- the session fails, the service lives
            self.log("error", where="session", detail=repr(e))
            self.emit("failed", session=s.id, reason="error", address=s.target, detail=repr(e))
        finally:
            s.state = "stopping"  # no more cancels, see Session.cancel
            if s.discovering and self.backend.ready:
                try:
                    await self.discover(s, False)
                except (BtError, asyncio.TimeoutError):
                    pass
            s.discovering = False
            s.state = "done"
            s.result = result
            if self.session is s:
                self.session = None
            dev = self.backend.devices.get(s.target) if s.target else None
            if dev:
                self.check_connected(dev)  # the new pad's "connected", held back until now
            found = [{"address": a, "name": v.get("name"), "icon": v.get("icon"), "class": v.get("cls"),
                      "rssi": v.get("rssi"), "rssi_max": v.get("rssi_max"), "verdict": v.get("verdict")}
                     for a, v in sorted(s.seen.items(), key=lambda kv: -kv[1]["rssi_max"])]
            self.emit("session_done", session=s.id, mode=s.mode, result=result,
                      address=s.target if result == "paired" else None, found=found)
            self.watch_kick()

    async def bond(self, address):
        """Pair, and take it back if we give up on it."""
        try:
            await self.backend.pair(address)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(self.backend.cancel_pairing(address), 2)
            except (BtError, asyncio.TimeoutError):
                pass
            raise
        except asyncio.TimeoutError:
            try:
                await asyncio.wait_for(self.backend.cancel_pairing(address), 2)
            except (BtError, asyncio.TimeoutError):
                pass
            raise SessionFailed("pair_failed", address, "timeout",
                                f"no answer to Pair in {self.args.pair_call_timeout:g} s")

    async def pair_flow(self, s):
        while True:
            s.state, s.target = "discovering", None
            await self.discover(s, True)
            dev = await self.next_candidate(s)
            address = dev.address
            s.state, s.target = "pairing", address
            # Inquiry and paging share the radio; Batocera pauses discovery
            # while it connects, and so do we.
            await self.discover(s, False)
            self.emit("pairing", session=s.id, address=address, name=dev.name, rssi=s.seen[address]["rssi"])
            if address in self.guards:
                # The pad the watch paired, now paired by hand: someone wants it.
                self.guard_keep(self.guards[address], "manual")
            try:
                await self.bond(address)
            except BtError as e:
                if e.short != "AlreadyExists":
                    raise SessionFailed("pair_failed", address, e.name, e.text)
                if address in s.repaired:
                    raise SessionFailed("already_exists", address, e.name,
                                        "still bonded after removing the old bond")
                # The Pi still holds a bond for this pad: it was reset, or
                # paired to another host since. Drop the old bond, then pair
                # it when discovery finds it again.
                s.repaired.add(address)
                await self.remove(dev, "repair")
                s.seen.pop(address, None)
                continue
            bonded = await self.wait_bonded(address)
            if bonded is False:
                # Paired but not bonded: it works until it disconnects, then
                # can't come back. Don't leave that half-state behind, but
                # report not_bonded even if the cleanup fails.
                try:
                    await self.remove(dev, None)
                except (BtError, asyncio.TimeoutError) as e:
                    self.log("remove_failed", address=address, detail=repr(e))
                raise SessionFailed("not_bonded", address, None,
                                    "Pair succeeded but BlueZ kept no bond; is the agent registered "
                                    "and Pairable on?")
            # Trusted before Connect, so the pad's own connection doesn't wait
            # on an AuthorizeService round trip.
            await self.backend.set_trusted(address, True)
            self.cooldown.pop(address, None)  # paired by hand: the watch's dislike of it is over
            self.emit("paired", session=s.id, address=address, name=dev.name, bonded=bonded)
            s.state = "connecting"
            await self.connect(address)
            s.state = "connected"
            return "paired"

    async def wait_bonded(self, address):
        bonded = await self.backend.get_bonded(address)
        if bonded is None:
            self.log("bonded_unknown", address=address, detail="this BlueZ has no Bonded property")
            return None
        deadline = time.monotonic() + self.args.bonded_wait
        while not bonded and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            dev = self.backend.devices.get(address)
            bonded = bool(dev and dev.bonded)
        return bonded

    async def connect(self, address):
        last = None
        for attempt in range(1, self.args.connect_attempts + 1):
            if address not in self.backend.devices:
                raise SessionFailed("connect_failed", address, None, "the device went away")
            try:
                await self.backend.connect(address)
                return
            except BtError as e:
                if e.short == "AlreadyConnected":
                    return
                last = e
            except asyncio.TimeoutError:
                last = BtError("timeout", "no answer to Connect")
            self.log("connect_retry", address=address, attempt=attempt, error=last.name, detail=last.text)
            if attempt < self.args.connect_attempts:
                await asyncio.sleep(self.args.connect_delay)
        raise SessionFailed("connect_failed", address, last.name,
                            "paired and trusted, but Connect kept failing; the pad may still connect itself")

    async def remove(self, dev, reason):
        address = dev.address
        was_paired = dev.paired
        self.removing[address] = self.removing.get(address, 0) + 1
        try:
            await self.backend.remove(address)
        finally:
            self.removing[address] -= 1
            if not self.removing[address]:
                del self.removing[address]
            self.removed_at[address] = time.monotonic()
        if reason and (was_paired or reason == "forget"):
            self.emit("forgotten", address=address, name=dev.name, reason=reason)

    # ── prompts ──
    async def agent_request(self, kind, address, **fields):
        """BlueZ is asking the agent something. Returns True to accept."""
        self.log("agent_request", request=kind, address=address, **fields)
        if self.args.read_only:
            return False
        for s in self.sessions():
            if s.target == address and s.state in ("pairing", "connecting"):
                # Our own pairing: BlueZ asks while it bonds, or when the pad
                # opens its HID channels before Trusted is set.
                self.log("agent_auto_accept", request=kind, address=address, mode=s.mode)
                return True
        if kind in ("pin_code", "passkey"):
            return False  # nobody on the sofa can type one
        if not self.clients:
            self.log("agent_reject", request=kind, address=address, detail="no client to ask")
            return False
        # The watch keeps out of the way from here until it's answered: a
        # burst stops, and a waiting pad's window holds (the prompt covers
        # its pop-up, and A on any pad answers the prompt).
        self.asking += 1
        self.watch_kick()
        try:
            # BlueZ can ask about a device before its InterfacesAdded reaches
            # us (a DualShock 4 just plugged in): give it a moment, for the name.
            dev = await self.wait_device(address, 1.0)
            self.prompt_seq += 1
            p = Prompt(self.prompt_seq, kind, address, fields, self.args.prompt_timeout)
            self.prompts[p.id] = p
            p.event = dict(id=p.id, request=kind, address=address, name=dev.name if dev else address,
                           icon=dev.icon if dev else None, timeout=p.timeout, **fields)
            self.emit("prompt", **p.event)
            try:
                accepted = await asyncio.wait_for(asyncio.shield(p.future), p.timeout)
                result = {True: "accepted", False: "rejected", None: "canceled"}[accepted]
            except asyncio.TimeoutError:
                accepted, result = False, "timeout"
            finally:
                self.prompts.pop(p.id, None)
        finally:
            self.asking -= 1
            self.watch_kick()
        self.emit("prompt_closed", id=p.id, result=result)
        if accepted and kind == "authorize_service":
            # BlueZ never trusts a DualShock 4 paired by cable; without this
            # every later connection would ask again.
            self.spawn(self.trust(address), "trust")
        return bool(accepted)

    async def wait_device(self, address, timeout):
        deadline = time.monotonic() + timeout
        while (dev := self.backend.devices.get(address)) is None and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        return dev

    async def trust(self, address):
        await asyncio.sleep(0)  # let the agent's reply go out first
        # Look the device up again: it may not have been on the bus yet when
        # BlueZ asked.
        dev = await self.wait_device(address, 5.0)
        if dev is None:
            self.log("trust_failed", address=address, detail="the device never appeared")
            return
        if dev.trusted:
            return
        try:
            await self.backend.set_trusted(address, True)
            self.log("trusted", address=address)
        except (BtError, KeyError, asyncio.TimeoutError) as e:
            self.log("trust_failed", address=address, detail=repr(e))

    def agent_cancel(self):
        for p in list(self.prompts.values()):
            if not p.future.done():
                p.future.set_result(None)

    # ── the watch: discovery bursts while the launcher is idle ──
    def watch_blocked(self):
        """Why no burst may run now, or None."""
        if self.args.read_only:
            return "read_only"
        if not self.auto_on:
            return "off"
        if not self.backend.ready:
            return "no_adapter"
        if self.sup_state is None:
            return "no_supervisor"  # a game may be running: we can't tell
        if self.sup_state != "idle":
            return "game"
        if self.session:
            return "session"
        if self.prompts or self.asking:
            return "prompt"
        if self.guards:
            return "waiting_for_keep"  # one new pad at a time
        return None

    def watch_state(self):
        if self.burst:
            return "burst" if self.burst.state in ("starting", "discovering") else self.burst.state
        why = self.watch_blocked()
        if why:
            return why
        return "pause" if self.watch_next > time.monotonic() else "ready"

    def watch_kick(self):
        """Something the watch depends on changed. A burst that may no
        longer run stops now, mid-burst. One already pairing a pad finishes
        its Pair: a cancelled Pair can still complete and leave a bonded pad
        nobody guards, and the pad is far more likely the player's than
        not. Its Connect retries go on through a game, so the pad works
        when the launcher is back, but not when a pair or scan session is
        waiting on them: the pad is bonded and trusted by then, can connect
        itself, and the guard still decides whether it stays."""
        why = self.watch_blocked()
        b = self.burst
        if why and b and (b.state in ("starting", "discovering") or why == "session" and b.state == "connecting"):
            b.cancel(why)
        self.watch_wake.set()
        for g in self.guards.values():
            g.wake.set()

    async def watch_loop(self):
        while True:
            try:
                await self.watch_step()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 -- the watch must outlive a bug in one burst
                self.log("error", where="watch", detail=repr(e))
                self.watch_next = time.monotonic() + self.args.auto_pause

    async def watch_step(self):
        self.watch_wake.clear()
        why = self.watch_blocked()
        wait = self.watch_next - time.monotonic()
        if why or wait > 0:
            try:
                await asyncio.wait_for(self.watch_wake.wait(), BLOCKED_RECHECK_S if why else wait)
            except asyncio.TimeoutError:
                pass
            return
        self.session_seq += 1
        s = Session(self.session_seq, "auto", self.args.transport, self.args.auto_rssi_min,
                    self.args.auto_burst)
        self.burst = s
        self.bursts += 1
        s.task = asyncio.ensure_future(self.run_burst(s))
        await asyncio.wait([s.task])
        # One that was cut short (a game, a session, a prompt) goes again
        # as soon as it may; one that ran its course rests first.
        if s.result not in self.INTERRUPTIONS:
            self.watch_next = time.monotonic() + self.args.auto_pause

    INTERRUPTIONS = ("off", "no_adapter", "no_supervisor", "game", "session", "prompt", "bluez_gone")

    async def run_burst(self, s):
        result, guard = "error", None
        try:
            if s.early_cancel:
                raise asyncio.CancelledError(s.early_cancel)
            s.state = "discovering"
            await self.discover(s, True)
            dev = await self.next_candidate(s)  # SessionFailed("timeout") once the burst is over
            address = dev.address
            s.state, s.target = "pairing", address
            await self.discover(s, False)
            self.log("auto_pairing", burst=s.id, address=address, name=dev.name, rssi=s.seen[address]["rssi"])
            try:
                await self.bond(address)
            except BtError as e:
                raise SessionFailed("pair_failed", address, e.name, e.text)
            bonded = await self.wait_bonded(address)
            if bonded is False:
                try:
                    await self.remove(dev, None)
                except (BtError, asyncio.TimeoutError) as e:
                    self.log("remove_failed", address=address, detail=repr(e))
                raise SessionFailed("not_bonded", address, None, "Pair succeeded but BlueZ kept no bond")
            # Ours now, until someone presses A on it or nobody does. A
            # press from here on counts, even before the pop-up shows.
            guard = Guard(address, dev.name)
            self.guards[address] = guard
            self.input_saw(guard)  # its input node may be up already
            await self.backend.set_trusted(address, True)
            s.state = "connecting"
            self.watch_kick()  # a session that came during the Pair doesn't wait out the retries
            try:
                await self.connect(address)
            except SessionFailed as e:
                # Paired and trusted, so it may connect itself: the guard
                # still decides whether it stays.
                self.log("auto_connect_failed", address=address, error=e.error, detail=e.detail)
            result = "paired"
        except SessionFailed as e:
            result = e.reason
            if e.reason != "timeout":
                self.log("auto_failed", burst=s.id, reason=e.reason, address=e.address, error=e.error,
                         detail=e.detail)
        except asyncio.CancelledError as e:
            result = (e.args[0] if e.args else None) or "canceled"
        except (BtError, asyncio.TimeoutError) as e:
            name = getattr(e, "name", "timeout")
            if s.target:
                self.log("auto_failed", burst=s.id, reason="error", address=s.target, error=name,
                         detail=getattr(e, "text", ""))
            else:
                # Discovery itself failing (an adapter rfkill'd, say) would
                # say so every 15 s: it goes in auto_burst, below.
                result = f"error: {name}"
        except Exception as e:  # noqa: BLE001 -- the burst fails, the service lives
            self.log("error", where="burst", detail=repr(e))
        finally:
            s.result = result
            s.state = "stopping"
            if s.discovering and self.backend.ready:
                try:
                    await self.discover(s, False)
                except (BtError, asyncio.TimeoutError):
                    pass
            s.discovering = False
            s.state = "done"
            if self.burst is s:
                self.burst = None
            if guard and not guard.outcome:
                self.guard_start(guard)  # first: nothing below may leave a pad unguarded
            if s.target and result != "paired" and not guard and s.target not in self.guards:
                # Don't try the same pad every 15 s: let it be for a minute.
                self.cooldown[s.target] = (time.monotonic() + AUTO_FAIL_RETRY_S, result)
            dev = self.backend.devices.get(s.target) if s.target else None
            if dev:
                self.check_connected(dev)
            gamepads = [{"address": a, "rssi": v.get("rssi"), "verdict": v.get("verdict")}
                        for a, v in s.seen.items() if v.get("icon") == GAMEPAD_ICON]
            if gamepads or result != "timeout":
                self.log("auto_burst", burst=s.id, result=result, gamepads=gamepads,
                         took=round(time.monotonic() - (s.deadline - s.window), 2))
            self.watch_kick()

    # ── the neighbour guard ──
    def paired_event(self, g):
        # Inquiry often has no name yet (BlueZ shows the address); by the
        # time the pad is connected it usually has.
        dev = self.backend.devices.get(g.address)
        if dev and dev.name != dev.address and dev.name != g.address.replace(":", "-"):
            g.name = dev.name
        return {"event": "auto_paired", "address": g.address, "name": g.name,
                "keep_by": round(g.keep_by if g.keep_by is not None else time.monotonic(), 3),
                "seconds": self.args.keep_window}

    def announce(self, g):
        """auto_paired, once, before any outcome."""
        if not g.announced:
            g.announced = True
            self.emit(**self.paired_event(g))

    def guard_start(self, g):
        if self.stopping:
            return  # it stays paired; see run()
        if not self.input_up:
            # Nothing can tell us whether anyone pressed A on it, and a pad
            # mustn't be forgotten because the check couldn't run.
            self.guard_keep(g, "no_input")
            return
        g.task = self.spawn(self.guard_run(g), "guard")

    def guard_counts(self):
        """The window only runs with the launcher in front and nothing over
        its pop-up: no game, no prompt, bluetoothd up."""
        return self.sup_state == "idle" and not (self.prompts or self.asking) and self.backend.ready

    async def guard_run(self, g):
        try:
            await self.guard_wait(g)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            # A guard stuck pending would block the watch for good, and a
            # broken guard is one that couldn't run: keep the pad.
            self.log("error", where="guard", address=g.address, detail=repr(e))
            if g.outcome in (None, "dropping"):
                g.outcome = None
                self.guard_keep(g, "error")

    async def guard_wait(self, g):
        while not g.outcome:
            g.wake.clear()
            if not self.guard_counts():
                if g.keep_by is not None:
                    self.log("guard_held", address=g.address, state=self.sup_state)
                g.keep_by = None
                try:
                    await asyncio.wait_for(g.wake.wait(), BLOCKED_RECHECK_S)
                except asyncio.TimeoutError:
                    pass
                continue
            if g.keep_by is None:
                # A fresh window each time the launcher comes back.
                g.keep_by = time.monotonic() + self.args.keep_window
                g.announced = True
                self.emit(**self.paired_event(g))
            left = g.keep_by - time.monotonic()
            if left <= 0:
                dev = self.backend.devices.get(g.address)
                if dev and dev.connected and not g.seen_in_input:
                    # Connected, but couchmix-input never listed a pad under
                    # its address: its key isn't its MAC (a clone reporting
                    # another), so an A press on it could never reach us.
                    # That's a check that couldn't run, not a no.
                    self.log("guard_unseen", address=g.address, input_keys=sorted(self.input_keys))
                    self.guard_keep(g, "unseen")
                    return
                await self.guard_drop(g, "timeout")
                return
            try:
                await asyncio.wait_for(g.wake.wait(), left)
            except asyncio.TimeoutError:
                pass

    def guard_keep(self, g, why):
        if g.outcome:
            return
        self.announce(g)
        g.outcome = "kept"
        self.guards.pop(g.address, None)
        self.emit("auto_pair_kept", address=g.address, name=g.name, why=why)
        g.wake.set()
        dev = self.backend.devices.get(g.address)
        if dev and not dev.trusted:
            self.spawn(self.trust(g.address), "trust")  # Trusted may have failed mid-pair
        self.watch_kick()

    def guard_gone(self, g, reason):
        """It went without us: forgotten from the menu, removed, or it
        dropped its own bond. Same as a drop, without RemoveDevice."""
        if g.outcome:
            return
        self.announce(g)
        g.outcome = "dropped"
        self.dropped(g, reason)

    def dropped(self, g, reason):
        self.guards.pop(g.address, None)
        self.cooldown[g.address] = (time.monotonic() + self.args.drop_cooldown, reason)
        self.emit("auto_pair_dropped", address=g.address, name=g.name, reason=reason,
                  cooldown=self.args.drop_cooldown)
        g.wake.set()
        self.watch_kick()

    async def guard_drop(self, g, reason):
        if g.outcome:
            return
        self.announce(g)
        g.outcome = "dropping"  # a late A press can't keep it now
        g.wake.set()
        attempt = 0
        while attempt < DROP_ATTEMPTS:
            if not self.backend.ready or time.monotonic() - self.backend.adapter_at < ADAPTER_SETTLE_S:
                # bluetoothd or the adapter is away, or just back and still
                # announcing its pads: a pad missing now isn't gone, and its
                # bond is on disk. Wait, or "dropped" would leave it bonded.
                g.wake.clear()
                try:
                    await asyncio.wait_for(g.wake.wait(), 0.5)
                except asyncio.TimeoutError:
                    pass
                continue
            attempt += 1
            dev = self.backend.devices.get(g.address)
            if dev is None:
                break  # already gone
            try:
                await self.remove(dev, "dropped")
                break
            except Exception as e:  # noqa: BLE001 -- anything but a clean removal is a try that failed
                if isinstance(e, BtError) and e.short == "DoesNotExist":
                    break
                self.log("drop_failed", address=g.address, attempt=attempt, detail=repr(e))
                if attempt < DROP_ATTEMPTS:
                    await asyncio.sleep(2.0)
        else:
            # Still paired after every try: say so rather than pretend.
            g.outcome = None
            self.guard_keep(g, "drop_failed")
            return
        g.outcome = "dropped"
        self.dropped(g, reason)

    # ── the supervisor and couchmix-input ──
    async def follow(self, path, name, on_up, on_msg, on_down):
        """Stay connected to a JSON-lines socket, as couchmix-input stays
        connected to the supervisor's."""
        logged = None
        while True:
            try:
                reader, writer = await asyncio.open_unix_connection(path, limit=LINE_LIMIT)
            except OSError as e:
                if logged is not False:
                    logged = False
                    self.log("link", to=name, up=False, path=path, detail=str(e))
                await asyncio.sleep(RETRY_S)
                continue
            logged = True
            self.log("link", to=name, up=True, path=path)
            try:
                on_up(writer)
                while line := await reader.readline():
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict):
                        try:
                            on_msg(msg)
                        except Exception as e:  # noqa: BLE001 -- one odd message mustn't cut the link
                            self.log("error", where=name, detail=repr(e))
            except (ConnectionError, ValueError):  # ValueError: a line past LINE_LIMIT
                pass
            finally:
                writer.close()
                self.log("link", to=name, up=False, path=path)
                logged = False
                on_down()
            await asyncio.sleep(RETRY_S)

    def sup_up(self, writer):
        writer.write(b'{"cmd": "status"}\n')

    def sup_msg(self, msg):
        if msg.get("reply_to") == "status" and msg.get("ok") or msg.get("event") == "state":
            state = msg.get("state")
            self.set_sup_state(state if isinstance(state, str) else None)

    def sup_down(self):
        self.set_sup_state(None)

    def set_sup_state(self, state):
        if state != self.sup_state:
            self.log("supervisor_state", state=state)
            self.sup_state = state
            self.watch_kick()

    def input_up_(self, writer):
        self.input_up = True

    def input_msg(self, msg):
        ev = msg.get("event")
        key = msg.get("key")
        if ev == "press" and msg.get("action") == "confirm":
            g = next((g for g in self.guards.values() if g.key == key), None)
            if g:
                if g.outcome:
                    self.log("guard_late_press", address=g.address, outcome=g.outcome)
                else:
                    self.guard_keep(g, "pressed")
            elif self.guards:
                # Worth knowing on a real pad: a key that isn't its MAC
                # would mean the guard can't ever keep it.
                self.log("guard_other_press", key=key, waiting=sorted(self.guards))
        elif ev == "pads":
            pads = msg.get("pads")
            self.input_keys = {p.get("key") for p in pads if isinstance(p, dict)} if isinstance(pads, list) else set()
            for g in self.guards.values():
                self.input_saw(g)

    def input_saw(self, g):
        if g.key in self.input_keys and not g.seen_in_input:
            g.seen_in_input = True
            self.log("guard_pad_seen", address=g.address)

    def input_down(self):
        self.input_up = False
        self.input_keys = set()
        if self.stopping:
            return  # we're the ones hanging up; run() leaves them paired
        # Presses can't reach us now. Keep every pad waiting rather than
        # drop one whose A press was lost.
        for g in list(self.guards.values()):
            self.guard_keep(g, "no_input")

    # ── commands ──
    def start_session(self, mode, msg):
        if self.session:
            return {"ok": False, "error": f"a {self.session.mode} session is running",
                    "session": self.session.describe()}
        if not self.backend.ready:
            return {"ok": False, "error": "no bluetooth adapter"}
        transport = msg.get("transport", self.args.transport)
        if transport not in TRANSPORTS:
            return {"ok": False, "error": f"transport must be one of {', '.join(TRANSPORTS)}"}
        if mode == "scan":
            window = float(msg.get("seconds", self.args.scan_seconds))
            rssi_min = None
        else:
            window = float(msg.get("timeout", self.args.pair_window))
            rssi_min = msg.get("rssi_min", self.args.rssi_min)
            # Checked here: a bad value would fail in the signal handler on
            # every reading, and the session would just never find anything.
            if rssi_min is not None and (isinstance(rssi_min, bool) or not isinstance(rssi_min, (int, float))):
                return {"ok": False, "error": "rssi_min must be a number or null"}
        self.session_seq += 1
        s = Session(self.session_seq, mode, transport, rssi_min, window)
        self.session = s
        s.task = asyncio.ensure_future(self.run_session(s))
        self.watch_kick()  # a burst still discovering stops now
        return {"ok": True, "session": s.describe()}

    def watch_view(self):
        now = time.monotonic()
        for a in [a for a, c in self.cooldown.items() if c[0] <= now]:
            del self.cooldown[a]
        return {"on": self.auto_on, "watch": self.watch_state(), "supervisor": self.sup_state,
                "input": self.input_up, "burst": self.burst.describe() if self.burst else None,
                "bursts": self.bursts, "pending": [g.describe() for g in self.guards.values()],
                "cooldown": [{"address": a, "left": round(c[0] - now, 1), "why": c[1]}
                             for a, c in sorted(self.cooldown.items())],
                "burst_s": self.args.auto_burst, "pause_s": self.args.auto_pause,
                "rssi_min": self.args.auto_rssi_min, "keep_window_s": self.args.keep_window,
                "drop_cooldown_s": self.args.drop_cooldown}

    async def handle(self, msg):
        cmd = msg.get("cmd")
        self.log("cmd", msg=msg)
        if cmd == "status":
            return {"ok": True, "backend": self.backend.name, "read_only": self.args.read_only,
                    **self.backend.info,
                    "session": self.session.describe() if self.session else None,
                    "prompts": [{"id": p.id, "request": p.kind, "address": p.address}
                                for p in self.prompts.values()],
                    "auto_pair": self.watch_view()}
        if cmd == "auto_pair":
            on = msg.get("on")
            if on is not None:
                if not isinstance(on, bool):
                    return {"ok": False, "error": "on must be true or false"}
                if on and self.args.read_only:
                    return {"ok": False, "error": "read-only: the watch pairs, so it stays off"}
                if on != self.auto_on:
                    self.auto_on = on
                    self.log("auto_pair_set", on=on)
                    self.watch_kick()
            return {"ok": True, "auto_pair": self.watch_view()}
        if cmd == "auto_pair_drop":
            g = self.guards.get(str(msg.get("address", "")).upper())
            if g is None or g.outcome:
                return {"ok": False, "error": "no pad is waiting to be kept at that address"}
            self.spawn(self.guard_drop(g, "dismissed"), "guard_drop")
            return {"ok": True}
        if cmd == "list":
            pads = [d.summary() for d in self.backend.devices.values() if d.paired or d.trusted]
            return {"ok": True, "pads": sorted(pads, key=lambda p: (p["name"] or "", p["address"]))}
        if cmd == "pair_start":
            if self.args.read_only:
                return {"ok": False, "error": "read-only: use scan"}
            return self.start_session("pair", msg)
        if cmd == "scan":
            return self.start_session("scan", msg)
        if cmd == "pair_cancel":
            if not self.session:
                return {"ok": False, "error": "no session"}
            self.session.cancel()
            return {"ok": True}
        if cmd == "forget":
            if self.args.read_only:
                return {"ok": False, "error": "read-only"}
            address = str(msg.get("address", "")).upper()
            dev = self.backend.devices.get(address)
            if dev is None:
                return {"ok": False, "error": f"no device {address}"}
            for s in self.sessions():
                if s.target == address:
                    s.cancel()
            try:
                await self.remove(dev, "forget")
            except BtError as e:
                return {"ok": False, "error": e.name, "detail": e.text}
            if address in self.guards:
                self.guard_gone(self.guards[address], "forgotten")
            return {"ok": True}
        if cmd == "answer":
            p = self.prompts.get(msg.get("id"))
            if p is None or p.future.done():
                return {"ok": False, "error": "no such prompt"}
            p.future.set_result(bool(msg.get("accept")))
            return {"ok": True}
        if cmd == "fake":
            if not isinstance(self.backend, FakeBackend):
                return {"ok": False, "error": "only the fake backend takes fake commands"}
            return await self.backend.fake(msg)
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    async def on_client(self, reader, writer):
        self.clients.append(writer)
        # A client that connects mid-prompt, like a restarted supervisor,
        # still gets to answer it.
        for p in list(self.prompts.values()):
            if not p.future.done():
                remaining = round(max(0.0, p.deadline - time.monotonic()), 1)
                self.send(writer, (json.dumps({"event": "prompt", **p.event, "timeout": remaining}) + "\n").encode())
        # And a restarted launcher gets the pop-up back.
        for g in list(self.guards.values()):
            if g.keep_by is not None and not g.outcome:
                self.send(writer, (json.dumps(self.paired_event(g)) + "\n").encode())
        try:
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                    if not isinstance(msg, dict):
                        raise ValueError
                except ValueError:
                    self.send(writer, b'{"ok": false, "error": "bad json"}\n')
                    continue
                try:
                    resp = await self.handle(msg)
                except Exception as e:  # noqa: BLE001 -- a bad command mustn't kill the client
                    self.log("error", where="command", cmd=msg.get("cmd"), detail=repr(e))
                    resp = {"ok": False, "error": repr(e)}
                resp["reply_to"] = msg.get("cmd")
                self.send(writer, (json.dumps(resp) + "\n").encode())
        except ConnectionError:
            pass
        finally:
            if writer in self.clients:
                self.clients.remove(writer)
            writer.close()

    async def run(self):
        path = self.args.socket
        if os.path.exists(path):
            os.remove(path)
        server = await asyncio.start_unix_server(self.on_client, path=path)
        self.log("start", pid=os.getpid(), args=vars(self.args))
        await self.backend.start(self)
        sd_notify("READY=1")
        print(f"couchmix-bt: listening on {path} ({self.backend.name} backend)", flush=True)
        if not self.args.read_only:
            self.links = [self.spawn(self.follow(self.args.supervisor_socket, "supervisor", self.sup_up,
                                                 self.sup_msg, self.sup_down), "supervisor_link"),
                          self.spawn(self.follow(self.args.input_socket, "input", self.input_up_,
                                                 self.input_msg, self.input_down), "input_link")]
            self.watch_task = self.spawn(self.watch_loop(), "watch")
        stop = asyncio.get_running_loop().create_future()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, lambda: stop.done() or stop.set_result(0))
        closed = asyncio.ensure_future(self.backend.wait_closed())
        await asyncio.wait([stop, closed], return_when=asyncio.FIRST_COMPLETED)
        code = 0 if stop.done() else 1
        if closed.done():
            self.log("bus_lost", detail="the system bus connection closed")
        # No new burst, and nothing more from the supervisor or couchmix-input.
        # A pad still waiting to be kept stays paired: the guard can't finish.
        self.stopping = True
        for t in [self.watch_task, *self.links, *(g.task for g in self.guards.values())]:
            if t:
                t.cancel()
        for s in self.sessions():
            if s.task:
                s.cancel()
                await asyncio.gather(s.task, return_exceptions=True)
        if self.guards:
            self.log("guard_unfinished", pads=sorted(self.guards), detail="stopping; they stay paired")
        await self.backend.stop()
        server.close()
        self.log("stop", code=code)
        return code


def send(path, line, follow):
    """--send: one command, its reply, then events until the session it
    started ends or --follow seconds pass. For poking at it over SSH."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(path)
        s.sendall(line.encode() + b"\n")
        s.settimeout(1.0)
        deadline = time.monotonic() + follow
        buf, replied = b"", False
        while not replied or time.monotonic() < deadline:
            try:
                data = s.recv(65536)
            except socket.timeout:
                continue
            if not data:
                break
            buf += data
            while b"\n" in buf:
                msg, buf = buf.split(b"\n", 1)
                print(msg.decode(), flush=True)
                rec = json.loads(msg)
                replied = replied or "reply_to" in rec
                if rec.get("event") == "session_done":
                    return 0
    return 0


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--backend", choices=["bluez", "fake"], default="bluez")
    p.add_argument("--socket", default=os.path.join(rt, "couchmix-bt.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--adapter", default=None, help="adapter name, e.g. hci0 (default: the first)")
    p.add_argument("--transport", choices=TRANSPORTS, default="bredr",
                   help="discovery transport; bredr finds classic pads fastest, auto adds LE pads")
    p.add_argument("--rssi-min", type=int, default=-80,
                   help="ignore gamepads weaker than this while pairing (dBm)")
    p.add_argument("--pair-window", type=float, default=60.0, help="seconds pair_start looks for a pad")
    p.add_argument("--scan-seconds", type=float, default=20.0)
    p.add_argument("--pair-call-timeout", type=float, default=40.0,
                   help="seconds to wait for Pair or Connect to answer")
    p.add_argument("--bonded-wait", type=float, default=2.0,
                   help="seconds to wait for Bonded after Pair returns")
    p.add_argument("--connect-attempts", type=int, default=5)
    p.add_argument("--connect-delay", type=float, default=1.0)
    p.add_argument("--prompt-timeout", type=float, default=30.0,
                   help="seconds before an unanswered prompt is rejected (BlueZ gives up at 60)")
    p.add_argument("--dbus-timeout", type=float, default=10.0)
    p.add_argument("--read-only", action="store_true",
                   help="discovery and agent registration only: never pair, trust, connect, remove "
                        "or change the adapter, and reject every agent request (and no watch)")
    p.add_argument("--supervisor-socket", default=os.path.join(rt, "couchmix.sock"),
                   help="followed for its state: the watch runs only while it's idle")
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"),
                   help="couchmix-input's: an A press on a new pad keeps it")
    p.add_argument("--no-auto-pair", dest="auto_pair", action="store_false",
                   help="start with the watch off (the auto_pair command turns it on)")
    p.add_argument("--auto-burst", type=float, default=5.0, help="seconds of discovery per burst")
    p.add_argument("--auto-pause", type=float, default=10.0, help="seconds between bursts")
    p.add_argument("--auto-rssi-min", type=int, default=-70,
                   help="the watch ignores gamepads weaker than this (dBm); stricter than --rssi-min, "
                        "since nobody chose to pair")
    p.add_argument("--keep-window", type=float, default=30.0,
                   help="seconds to press A on a pad the watch paired, or it's dropped")
    p.add_argument("--drop-cooldown", type=float, default=600.0,
                   help="seconds the watch leaves a dropped pad alone (pairing by hand still works)")
    p.add_argument("--send", metavar="JSON", help="send one command to a running manager and print "
                   "what comes back, e.g. --send '{\"cmd\": \"scan\"}'")
    p.add_argument("--follow", type=float, default=0.0,
                   help="with --send: keep printing events for this many seconds")
    args = p.parse_args()
    if args.send:
        sys.exit(send(args.socket, args.send, args.follow))
    backend = FakeBackend(args) if args.backend == "fake" else BluezBackend(args)
    sys.exit(asyncio.run(Manager(args, backend).run()))


if __name__ == "__main__":
    main()
