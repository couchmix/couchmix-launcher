#!/usr/bin/env python3
"""A host on the network that claims the console's enrolling service
(milestone 020's review): it announces "Couchmix on couchmix" as a
_couchmix-dev._tcp service of its own, and answers every question about it,
avahi's probes too, so avahi on the console sees its name taken. mdns.py
must then publish under avahi's next name, rather than stay withdrawn while
the state says advertised. system/sim/devmode/run.py runs it in "the Mac's"
container. Standard library only.

  spoof_mdns.py IP [SECONDS]
"""

import socket
import struct
import sys
import time

GROUP, PORT = "224.0.0.251", 5353
SERVICE = "_couchmix-dev._tcp.local"
INSTANCE = "Couchmix on couchmix." + SERVICE
HOST = "spoof.local"


def name(n):
    out = b""
    for label in n.rstrip(".").split("."):
        b = label.encode()
        out += bytes([len(b)]) + b
    return out + b"\0"


def rr(n, rtype, rdata, flush=True, ttl=120):
    return name(n) + struct.pack("!HHIH", rtype, 0x8001 if flush else 1, ttl, len(rdata)) + rdata


def answer(ip):
    txt = b"".join(bytes([len(t)]) + t for t in (b"user=couchmix", b"v=1"))
    records = [rr(SERVICE, 12, name(INSTANCE), flush=False),
               rr(INSTANCE, 33, struct.pack("!HHH", 0, 0, 7979) + name(HOST)),
               rr(INSTANCE, 16, txt),
               rr(HOST, 1, socket.inet_aton(ip))]
    return struct.pack("!HHHHHH", 0, 0x8400, 0, len(records), 0, 0) + b"".join(records)


def main():
    ip = sys.argv[1]
    until = time.monotonic() + (float(sys.argv[2]) if len(sys.argv) > 2 else 60)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("", PORT))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + socket.inet_aton(ip))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    msg = answer(ip)
    s.sendto(msg, (GROUP, PORT))
    print("announced", flush=True)
    s.settimeout(0.5)
    sent = 1
    while time.monotonic() < until:
        try:
            data, src = s.recvfrom(9000)
        except socket.timeout:
            continue
        if src[0] == ip or len(data) < 12 or struct.unpack("!H", data[2:4])[0] & 0x8000:
            continue  # its own, or an answer
        if b"couchmix-dev" in data or b"Couchmix on couchmix" in data:
            if src[1] != PORT:
                # A one-shot question from a port of its own (couchmix-dev's,
                # RFC 6762's legacy unicast): answered straight back, its ID
                # kept, as a responder does.
                s.sendto(data[:2] + msg[2:], src)
            else:
                s.sendto(msg, (GROUP, PORT))
            sent += 1
    print(f"answered {sent - 1} questions", flush=True)


if __name__ == "__main__":
    main()
