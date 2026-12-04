#!/usr/bin/env python3
"""The computer's side of pairing from the card (couchmix-system's
devmode.py has the protocol), written out from the protocol rather than
taken from the kit, so the console's side is checked on its own:
system/sim/devmode/run.py runs it in "the computer's" container.
Standard library only.

  card_pair.py HOST PORT SECRET_HEX [--wrong-ack]

Prints one JSON line: {"hello": the console's reply, "mac_ok": bool,
"ack": the reply to card_ack (none when the mac didn't check out)}.
"""

import hashlib
import hmac
import json
import secrets
import socket
import sys


def main(argv):
    host, port, secret = argv[0], int(argv[1]), bytes.fromhex(argv[2])
    wrong = "--wrong-ack" in argv[3:]
    nc = secrets.token_hex(32)
    out = {"hello": None, "mac_ok": False, "ack": None}
    with socket.create_connection((host, port), timeout=10) as s:
        f = s.makefile("rb")
        s.sendall((json.dumps({"card": 1, "card_id": hashlib.sha256(secret).hexdigest()[:16], "nonce": nc,
                               "name": "e2e computer"}) + "\n").encode())
        r = out["hello"] = json.loads(f.readline())
        if r.get("ok"):
            msg = "\n".join(("couchmix-card-v1", nc, r["nonce"], r["id"], r["host_key"], r["user"])).encode()
            out["mac_ok"] = hmac.compare_digest(r["mac"], hmac.new(secret, msg, hashlib.sha256).hexdigest())
            if out["mac_ok"]:
                key = secrets.token_bytes(32) if wrong else secret
                ack = hmac.new(key, f"couchmix-card-ack-v1\n{r['nonce']}".encode(), hashlib.sha256).hexdigest()
                s.sendall((json.dumps({"card_ack": ack}) + "\n").encode())
                out["ack"] = json.loads(f.readline())
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
