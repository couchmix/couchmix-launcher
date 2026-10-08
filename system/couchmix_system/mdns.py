"""Advertise a service over mDNS for as long as this runs, through
avahi-daemon's D-Bus API: developer mode's enrolling listener (devmode.py),
as a _couchmix-dev._tcp service that couchmix-dev enroll looks for.
avahi-publish does the same, but Raspberry Pi OS Lite has no avahi-utils;
it has python3-dbus-fast, which couchmix-bt uses. The same arguments as
avahi-publish's, so either can be devmode's publisher:

  python3 mdns.py -s NAME TYPE PORT [TXT...]

It prints "published" once avahi has the record, and withdraws it on
SIGTERM or SIGINT.
"""

import asyncio
import os
import shutil
import signal
import sys

AVAHI = "org.freedesktop.Avahi"
UNSPEC = -1  # every interface, IPv4 and IPv6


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
    await call(group, "EntryGroup", "AddService", "iiussssqaay",
               [UNSPEC, UNSPEC, 0, name, kind, "", "", port, [t.encode() for t in txt]])
    await call(group, "EntryGroup", "Commit")
    print("published", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    try:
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
