"""Advertise a service over mDNS for as long as this runs, through
avahi-daemon's D-Bus API: developer mode's enrolling listener (devmode.py),
as a _couchmix-dev._tcp service that couchmix-dev enroll looks for.
avahi-publish does the same, but Raspberry Pi OS Lite has no avahi-utils;
it has python3-dbus-fast, which couchmix-bt uses. The same arguments as
avahi-publish's, so either can be devmode's publisher:

  python3 mdns.py -s NAME TYPE PORT [TXT...]

It prints "published" once avahi has the record, and withdraws it on
SIGTERM or SIGINT. If another host claims the same name (avahi finds a
collision, and takes the record off the network), it's published again
under avahi's next name for it ("Couchmix on couchmix #2"), as
avahi-publish does, so nothing can take it away by naming itself the
same; a group avahi gives up on ends this with an error, so the state
doesn't say advertised when it isn't.
"""

import asyncio
import os
import shutil
import signal
import sys

AVAHI = "org.freedesktop.Avahi"
UNSPEC = -1  # every interface, IPv4 and IPv6
# avahi's EntryGroup states.
UNCOMMITED, REGISTERING, ESTABLISHED, COLLISION, FAILURE = range(5)
RENAMES_MAX = 10


async def publish(name, kind, port, txt):
    from dbus_fast import BusType, Message, MessageType
    from dbus_fast.aio import MessageBus

    bus = await MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=False).connect()

    async def call(path, iface, member, sig="", body=()):
        reply = await bus.call(Message(destination=AVAHI, path=path, interface=f"{AVAHI}.{iface}", member=member,
                                       signature=sig, body=list(body)))
        if reply.message_type == MessageType.ERROR:
            raise RuntimeError(f"{reply.error_name}: {reply.body[0] if reply.body else ''}")
        return reply.body

    (group,) = await call("/", "Server", "EntryGroupNew")
    states = asyncio.Queue()

    def on_signal(msg):
        if msg.message_type == MessageType.SIGNAL and msg.path == group and msg.member == "StateChanged":
            states.put_nowait(msg.body[0])
    bus.add_message_handler(on_signal)
    await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                           interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                           body=[f"type='signal',sender='{AVAHI}',path='{group}',"
                                 f"interface='{AVAHI}.EntryGroup',member='StateChanged'"]))

    async def add(name):
        """The service under name, or avahi's next name for it while that
        one's taken here already. The name it went out under."""
        for _ in range(RENAMES_MAX):
            try:
                await call(group, "EntryGroup", "AddService", "iiussssqaay",
                           [UNSPEC, UNSPEC, 0, name, kind, "", "", port, [t.encode() for t in txt]])
                await call(group, "EntryGroup", "Commit")
                return name
            except RuntimeError as e:
                if "Collision" not in str(e):
                    raise
                name = await rename(name)
        raise RuntimeError(f"no free name after {RENAMES_MAX} tries")

    async def rename(old):
        (new,) = await call("/", "Server", "GetAlternativeServiceName", "s", [old])
        print(f"collision: {old!r} is taken, as {new!r} now", flush=True)
        return new

    name = await add(name)
    print("published", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    renames = 0
    try:
        while not stop.is_set():
            waiter = asyncio.ensure_future(states.get())
            stopper = asyncio.ensure_future(stop.wait())
            done, _ = await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
            for f in (waiter, stopper):
                if f not in done:
                    f.cancel()
            if waiter not in done:
                break
            state = waiter.result()
            if state == COLLISION:
                # Another host has the name: avahi has taken ours off the
                # network. Back under the next name.
                renames += 1
                if renames > RENAMES_MAX:
                    raise RuntimeError(f"collisions, {RENAMES_MAX} names running")
                await call(group, "EntryGroup", "Reset")
                name = await add(await rename(name))
            elif state == FAILURE:
                raise RuntimeError("avahi gave up on the record")
        await asyncio.wait_for(call(group, "EntryGroup", "Free"), 2)
    finally:
        bus.disconnect()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 4 or argv[0] != "-s" or not argv[3].isdigit() or not 0 < int(argv[3]) < 65536:
        print("usage: mdns.py -s NAME TYPE PORT [TXT...]", file=sys.stderr)
        return 2
    try:
        import dbus_fast  # noqa: F401
    except ImportError:
        # No dbus-fast: avahi-publish does the same, where it's installed.
        if shutil.which("avahi-publish"):
            os.execvp("avahi-publish", ["avahi-publish", *argv])
        print("mdns.py: neither python3-dbus-fast nor avahi-publish", file=sys.stderr)
        return 1
    try:
        asyncio.run(publish(argv[1], argv[2], int(argv[3]), argv[4:]))
    except Exception as e:  # noqa: BLE001
        print(f"mdns.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
