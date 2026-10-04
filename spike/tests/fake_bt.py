#!/usr/bin/env python3
"""A stand-in couchmix-bt for the launchers' tests: milestone 012's
pairing protocol with nothing behind it, so a test says which pads turn
up and when.

  {"cmd": "pair_start", "multi": true, "rssi_min": -85}
      a session that pairs and connects every pad put in pairing mode
      (advertise), one after the other, until pair_cancel; then one
      session_done. Refused while a session runs (with that session).
  {"cmd": "pair_start", ...} without multi: pairs the first pad, then
      session_done, as before milestone 012.
  {"cmd": "pair_cancel"}, {"cmd": "status"}, {"cmd": "list"},
  {"cmd": "forget", "address": ...}, {"cmd": "answer", "id": ..., "accept": ...}
  {"cmd": "auto_pair", ...}, {"cmd": "auto_pair_drop", ...}: refused, as
      couchmix-bt refuses them now.
  {"cmd": "fake", "op": "advertise", "address": ..., "name": ...}
      a pad in pairing mode; also op "prompt" (a BlueZ yes/no) and
      "unadvertise".

Events as couchmix-bt sends them: pairing, paired, connected (per pad,
with the session's id) and session_done, forgotten, prompt and
prompt_closed. A test can also call advertise() and prompt() directly, and
read cmds (every command, in order) and sessions.

  python3 tests/fake_bt.py [--socket PATH]
"""

import argparse
import json
import os
import socket
import threading
import time

REMOVED = "unknown command {!r}: removed in milestone 012; pads pair on the launcher's pairing screen"


class FakeBt:
    def __init__(self, path, step=0.15):
        self.path = path
        self.step = step  # between a pad's pairing, paired and connected
        self.lock = threading.RLock()
        self.clients = []
        self.cmds = []
        self.paired = {}  # address -> {"name", "connected"}
        self.waiting = []  # [address, name] in pairing mode, not yet paired
        self.session = None  # {"id", "mode", "multi", "found": [...]}
        self.sessions = []  # every session's describe(), as started
        self.seq = 0
        self.prompt_id = 0
        self.after = []  # run once the reply is out
        if os.path.exists(path):
            os.remove(path)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(8)
        threading.Thread(target=self.accept, daemon=True).start()

    # ── what a test does ──
    def advertise(self, address, name):
        """A pad put in pairing mode: a session pairs it."""
        with self.lock:
            self.waiting.append([address.upper(), name])
        self.kick()

    def prompt(self, address, name="Wireless Controller", request="authorization"):
        with self.lock:
            self.prompt_id += 1
            pid = self.prompt_id
        self.emit({"event": "prompt", "id": pid, "request": request, "address": address, "name": name,
                   "timeout": 30})
        return pid

    def sent(self, cmd):
        with self.lock:
            return [c for c in self.cmds if c.get("cmd") == cmd]

    def close(self):
        try:
            self.srv.close()
        except OSError:
            pass
        with self.lock:
            for c in self.clients:
                try:
                    c.shutdown(socket.SHUT_RDWR)
                    c.close()
                except OSError:
                    pass
            self.clients = []

    # ── the session ──
    def describe(self):
        s = self.session
        return {"id": s["id"], "mode": "pair", "state": "discovering", "multi": s["multi"],
                "rssi_min": s["rssi_min"]} if s else None

    def kick(self):
        threading.Thread(target=self.pair_waiting, daemon=True).start()

    def pair_waiting(self):
        """Pair what's in pairing mode, one pad at a time, while a session runs."""
        with self.lock:
            s = self.session
            if not s or s.get("busy") or not self.waiting:
                return
            s["busy"] = True
            address, name = self.waiting.pop(0)
        sid = s["id"]
        for event in ("pairing", "paired"):
            self.emit({"event": event, "session": sid, "address": address, "name": name,
                       **({"rssi": -60} if event == "pairing" else {"bonded": True})})
            time.sleep(self.step)
        with self.lock:
            self.paired[address] = {"name": name, "connected": True}
        self.emit({"event": "connected", "address": address, "name": name, "icon": "input-gaming"})
        with self.lock:
            s["busy"] = False
            s["found"].append(address)
            done = not s["multi"] and self.session is s
        if done:
            self.end("paired", address)
        else:
            self.kick()

    def end(self, result, address=None):
        with self.lock:
            s, self.session = self.session, None
        if s:
            self.emit({"event": "session_done", "session": s["id"], "mode": "pair", "result": result,
                       "address": address, "found": []})

    # ── commands ──
    def handle(self, msg):
        cmd = msg.get("cmd")
        with self.lock:
            self.cmds.append(msg)
        if cmd == "status":
            return {"ok": True, "backend": "fake", "session": self.describe(), "prompts": []}
        if cmd == "list":
            with self.lock:
                pads = [{"address": a, "name": p["name"], "paired": True, "trusted": True,
                         "connected": p["connected"], "battery": None} for a, p in sorted(self.paired.items())]
            return {"ok": True, "pads": pads}
        if cmd == "pair_start":
            with self.lock:
                if self.session:
                    return {"ok": False, "error": "a pair session is running", "session": self.describe()}
                self.seq += 1
                self.session = {"id": self.seq, "multi": msg.get("multi") is True, "found": [],
                                "rssi_min": msg.get("rssi_min")}
                self.sessions.append(self.describe())
                d = self.describe()
                self.after.append(self.kick)  # its events follow the reply, as couchmix-bt's do
            return {"ok": True, "session": d}
        if cmd == "pair_cancel":
            if not self.session:
                return {"ok": False, "error": "no session"}
            with self.lock:
                self.after.append(lambda: self.end("canceled"))
            return {"ok": True}
        if cmd == "forget":
            address = str(msg.get("address", "")).upper()
            with self.lock:
                p = self.paired.pop(address, None)
            if not p:
                return {"ok": False, "error": f"no device {address}"}
            self.emit({"event": "forgotten", "address": address, "name": p["name"], "reason": "forget"})
            return {"ok": True}
        if cmd == "answer":
            self.emit({"event": "prompt_closed", "id": msg.get("id"),
                       "result": "accepted" if msg.get("accept") else "rejected"})
            return {"ok": True}
        if cmd == "fake":
            op = msg.get("op")
            if op == "advertise":
                self.advertise(msg.get("address", "E4:17:D8:00:00:01"), msg.get("name") or "Pro Controller")
            elif op == "unadvertise":
                with self.lock:
                    self.waiting = []
            elif op == "prompt":
                return {"ok": True, "id": self.prompt(msg.get("address", "1C:A0:B8:00:00:01"))}
            return {"ok": True}
        if cmd in ("auto_pair", "auto_pair_drop"):
            return {"ok": False, "error": REMOVED.format(cmd)}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # ── sockets ──
    def emit(self, msg):
        line = (json.dumps(msg) + "\n").encode()
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sendall(line)
                except OSError:
                    self.clients.remove(c)

    def accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            with self.lock:
                self.clients.append(c)
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, c):
        buf = b""
        while True:
            try:
                data = c.recv(65536)
            except OSError:
                data = b""
            if not data:
                with self.lock:
                    if c in self.clients:
                        self.clients.remove(c)
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                with self.lock:
                    r = self.handle(msg if isinstance(msg, dict) else {})
                    r["reply_to"] = msg.get("cmd") if isinstance(msg, dict) else None
                    try:
                        c.sendall((json.dumps(r) + "\n").encode())
                    except OSError:
                        pass
                    after, self.after = self.after, []
                for fn in after:
                    fn()


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix-bt.sock"))
    a = p.parse_args()
    FakeBt(a.socket)
    print(f"fake-bt: listening on {a.socket}", flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
