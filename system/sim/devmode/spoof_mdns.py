#!/usr/bin/env python3
"""A host on the network that claims the console's own record: it
announces INSTANCE (the console's, "Couchmix a1b2") as a _couchmix._tcp
service of its own, with whatever TXT it's given (the console's id,
copied: the id is public), and answers every question about it, avahi's
probes too, so avahi on the console sees its name taken. mdns.py must
then publish under avahi's next name, rather than stay withdrawn, and
couchmix-dev find must see one id from two machines and say so.
system/sim/devmode/run.py runs it in "the computer's"
container. Standard library only.

  spoof_mdns.py IP SECONDS INSTANCE [TXT...]
"""

import socket
import struct
import sys
import time

GROUP, PORT = "224.0.0.251", 5353
SERVICE = "_couchmix._tcp.local"
HOST = "spoof.local"


def name(n):
    out = b""
    for label in n.rstrip(".").split("."):
        b = label.encode()
        out += bytes([len(b)]) + b
    return out + b"\0"


def rr(n, rtype, rdata, flush=True, ttl=120):
    return name(n) + struct.pack("!HHIH", rtype, 0x8001 if flush else 1, ttl, len(rdata)) + rdata


def answer(ip, instance, txt):
    full = instance + "." + SERVICE
    txt = b"".join(bytes([len(t)]) + t for t in (x.encode() for x in txt))
    records = [rr(SERVICE, 12, name(full), flush=False),
               rr(full, 33, struct.pack("!HHH", 0, 0, 7979) + name(HOST)),
               rr(full, 16, txt),
               rr(HOST, 1, socket.inet_aton(ip))]
    return struct.pack("!HHHHHH", 0, 0x8400, 0, len(records), 0, 0) + b"".join(records)


def main():
    ip = sys.argv[1]
    until = time.monotonic() + float(sys.argv[2])
    instance, txt = sys.argv[3], sys.argv[4:]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("", PORT))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(GROUP) + socket.inet_aton(ip))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    msg = answer(ip, instance, txt)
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
        if b"_couchmix" in data or instance.encode() in data:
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
