"""Advertise a service over mDNS for as long as this runs, through
avahi-daemon's D-Bus API: the console's own _couchmix._tcp record
(announce.py), always out, that couchmix-dev find looks for.
avahi-publish does the same, but Raspberry Pi OS Lite has no avahi-utils;
it has python3-dbus-fast, which couchmix-bt uses. The same arguments as
avahi-publish's:

  python3 mdns.py [--stdin] -s NAME TYPE PORT [TXT...]

It prints "published<TAB>NAME<TAB>HOST" once avahi has established the
record (probed for it on the network and announced it), with the name it
went out under and avahi's host name (couchmix.local, or couchmix-2.local
when another host has that one), and again each time it's out again
after either changes. It withdraws it on SIGTERM or SIGINT.

With --stdin, the TXT can change while it's out: one JSON object a line,
{"txt": ["k=v", ...]}, each applied with UpdateServiceTxt, so there's no
gap while avahi probes the name again. Stdin's end withdraws it, so the
record goes when the service that started this does, however it ends.

If another host claims the same name (avahi finds a collision, and takes
the record off the network), it's published again under avahi's next name
for it ("Couchmix 21a4 #2"), as avahi-publish does, so nothing can take it
away by naming itself the same; the count of those is started over once a
name has held for a minute, so a long life of rare collisions doesn't run
out of tries. If another host has the console's host name, avahi takes the
next one, and the record is put in again once avahi runs under it (its
SRV names the host). A group avahi gives up on, or avahi leaving the bus,
ends this with an error (exit 1), so the state doesn't say advertised
when it isn't: announce.py starts it again.

Record holds the state handling, apart from the bus, so the tests run it
against a fake avahi (tests/test_announce.py).
"""

import asyncio
import json
import os
import signal
import sys
import time

AVAHI = "org.freedesktop.Avahi"
UNSPEC = -1  # every interface, IPv4 and IPv6
# avahi's EntryGroup states.
UNCOMMITED, REGISTERING, ESTABLISHED, COLLISION, FAILURE = range(5)
# and its Server's.
S_INVALID, S_REGISTERING, S_RUNNING, S_COLLISION, S_FAILURE = range(5)
RENAMES_MAX = 10
RENAMES_RESET_S = 60.0  # a name that's held this long starts the count of renames over
TXT_MAX = 255  # bytes in one TXT string (DNS's limit)
LINE_MAX = 16384  # one stdin line, at most


def parse_txt(line):
    """The TXT strings in one stdin line, or None if it isn't
    {"txt": [str, ...]} with each one TXT can carry."""
    try:
        msg = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    txt = msg.get("txt") if isinstance(msg, dict) else None
    if not isinstance(txt, list) or not all(isinstance(t, str) and 0 < len(t.encode()) <= TXT_MAX for t in txt):
        return None
    return txt


class Record:
    """One service kept out through avahi. call(path, iface, member, sig,
    body) is a D-Bus call to avahi, its reply's body (RuntimeError for an
    error reply); out(line) is where the published lines go."""

    def __init__(self, call, name, kind, port, txt, out, clock=time.monotonic):
        self.call, self.out, self.clock = call, out, clock
        self.name, self.kind, self.port, self.txt = name, kind, port, list(txt)
        self.group = None
        self.added = False  # in the group, committed
        self.stale = False  # avahi's host name changed under it: in again once avahi runs
        self.renames = 0
        self.established_at = None

    async def start(self):
        (self.group,) = await self.call("/", "Server", "EntryGroupNew")
        (state,) = await self.call("/", "Server", "GetState")
        if state == S_RUNNING:
            await self.add(self.name)
        # Otherwise avahi is registering its host name: in once it runs.

    async def add(self, name):
        """The service under name, or avahi's next name for it while that
        one's taken here already."""
        for _ in range(RENAMES_MAX):
            try:
                await self.call(self.group, "EntryGroup", "AddService", "iiussssqaay",
                                [UNSPEC, UNSPEC, 0, name, self.kind, "", "", self.port, self.encoded()])
                await self.call(self.group, "EntryGroup", "Commit")
                self.name, self.added, self.established_at = name, True, None
                return
            except RuntimeError as e:
                if "Collision" not in str(e):
                    raise
                name = await self.rename(name)
        raise RuntimeError(f"no free name after {RENAMES_MAX} tries")

    async def again(self, name):
        await self.call(self.group, "EntryGroup", "Reset")
        self.added = False
        await self.add(name)

    async def rename(self, old):
        (new,) = await self.call("/", "Server", "GetAlternativeServiceName", "s", [old])
        print(f"collision: {old!r} is taken, as {new!r} now", file=sys.stderr, flush=True)
        return new

    def encoded(self):
        return [t.encode() for t in self.txt]

    async def group_state(self, state):
        if state == ESTABLISHED:
            self.established_at = self.clock()
            try:
                (host,) = await self.call("/", "Server", "GetHostNameFqdn")
            except RuntimeError:
                host = ""
            self.out(f"published\t{self.name}\t{host}")
        elif state == COLLISION:
            # Another host has the name: avahi has taken ours off the
            # network. Back under the next name.
            held = self.established_at is not None and self.clock() - self.established_at >= RENAMES_RESET_S
            self.renames = 1 if held else self.renames + 1
            if self.renames > RENAMES_MAX:
                raise RuntimeError(f"collisions, {RENAMES_MAX} names running")
            await self.again(await self.rename(self.name))
        elif state == FAILURE:
            raise RuntimeError("avahi gave up on the record")

    async def server_state(self, state):
        if state in (S_REGISTERING, S_COLLISION):
            # A host name collision: avahi picks the next host name and
            # registers it. Our SRV still names the old one.
            self.stale = True
        elif state == S_RUNNING and (self.stale or not self.added):
            self.stale = False
            await self.again(self.name)

    async def set_txt(self, txt):
        if txt == self.txt:
            return
        self.txt = list(txt)
        if not self.added:
            return  # it goes in with the next add
        try:
            await self.call(self.group, "EntryGroup", "UpdateServiceTxt", "iiusssaay",
                            [UNSPEC, UNSPEC, 0, self.name, self.kind, "", self.encoded()])
        except RuntimeError as e:
            print(f"mdns.py: TXT update: {e}; putting it in again", file=sys.stderr, flush=True)
            await self.again(self.name)

    async def withdraw(self):
        if self.group:
            await asyncio.wait_for(self.call(self.group, "EntryGroup", "Free"), 2)


async def serve(rec, events):
    """rec's events until one ends it: ("group" | "server", state),
    ("txt", [...]), ("stop", None), or ("gone", None), avahi off the bus,
    which raises."""
    await rec.start()
    while True:
        kind, value = await events.get()
        if kind == "group":
            await rec.group_state(value)
        elif kind == "server":
            await rec.server_state(value)
        elif kind == "txt":
            await rec.set_txt(value)
        elif kind == "gone":
            raise RuntimeError("avahi left the bus")
        elif kind == "stop":
            return


class StdinLines:
    """Stdin, read on the loop: each good line a ("txt", [...]) event, its
    end a stop."""

    def __init__(self, loop, events, fd=0):
        self.loop, self.events, self.fd = loop, events, fd
        self.buf = b""
        os.set_blocking(fd, False)
        loop.add_reader(fd, self.readable)

    def readable(self):
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self.loop.remove_reader(self.fd)
            self.events.put_nowait(("stop", None))
            return
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            self.line(line)
        if len(self.buf) > LINE_MAX:
            self.buf = b""
            print("mdns.py: a stdin line too long, dropped", file=sys.stderr, flush=True)

    def line(self, line):
        if not line.strip():
            return
        txt = parse_txt(line)
        if txt is None:
            print(f"mdns.py: not a TXT line: {line[:80]!r}", file=sys.stderr, flush=True)
        else:
            self.events.put_nowait(("txt", txt))


async def publish(name, kind, port, txt, stdin=False):
    from dbus_fast import BusType, Message, MessageType
    from dbus_fast.aio import MessageBus

    bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=False).connect()
    events = asyncio.Queue()

    async def call(path, iface, member, sig="", body=()):
        reply = await bus.call(Message(destination=AVAHI, path=path, interface=f"{AVAHI}.{iface}", member=member,
                                       signature=sig, body=list(body)))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(f"{reply.error_name}: {reply.body[0] if reply.body else ''}")
        return reply.body

    rec = Record(call, name, kind, port, txt, lambda line: print(line, flush=True))

    def on_signal(msg):
        if msg.message_type != MessageType.SIGNAL:
            return
        if msg.member == "StateChanged" and msg.interface == f"{AVAHI}.EntryGroup":
            if rec.group and msg.path == rec.group:
                events.put_nowait(("group", msg.body[0]))
        elif msg.member == "StateChanged" and msg.interface == f"{AVAHI}.Server" and msg.path == "/":
            events.put_nowait(("server", msg.body[0]))
        elif msg.member == "NameOwnerChanged" and len(msg.body) == 3 and msg.body[0] == AVAHI \
                and not msg.body[2]:
            events.put_nowait(("gone", None))
    bus.add_message_handler(on_signal)
    # Every group's StateChanged, ours told apart by its path: matched
    # before the group's made, so none of its signals are missed.
    for rule in (f"type='signal',sender='{AVAHI}',interface='{AVAHI}.EntryGroup',member='StateChanged'",
                 f"type='signal',sender='{AVAHI}',path='/',interface='{AVAHI}.Server',member='StateChanged'",
                 "type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',"
                 f"member='NameOwnerChanged',arg0='{AVAHI}'"):
        await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                               interface="org.freedesktop.DBus", member="AddMatch", signature="s", body=[rule]))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, events.put_nowait, ("stop", None))
    if stdin:
        StdinLines(loop, events)
    lost = asyncio.ensure_future(bus.wait_for_disconnect())
    lost.add_done_callback(lambda _: events.put_nowait(("gone", None)))
    try:
        await serve(rec, events)
        await rec.withdraw()
    finally:
        bus.disconnect()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    stdin = argv[:1] == ["--stdin"]
    if stdin:
        argv = argv[1:]
    if len(argv) < 4 or argv[0] != "-s" or not argv[3].isdigit() or not 0 < int(argv[3]) < 65536:
        print("usage: mdns.py [--stdin] -s NAME TYPE PORT [TXT...]", file=sys.stderr)
        return 2
    try:
        asyncio.run(publish(argv[1], argv[2], int(argv[3]), argv[4:], stdin))
    except Exception as e:  # noqa: BLE001
        print(f"mdns.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
