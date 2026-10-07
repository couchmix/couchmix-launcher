#!/usr/bin/env python3
"""library_pi_test.py: the library on the real Pi (milestone 003, task 8).

Runs against the live supervisor (and launcher) on the Pi:

  1. Add a real cart from a real host (GitHub), download it, play it, quit,
     and find its save under saves/, outside the library.
  2. Validate a GL cart (apitest, a 4 MB Defold example) the way an install
     does (every entry inflated once for its CRC) and time it.
  3. Play it while a 200 MB download (near the old 256 MiB cart cap) runs at the worker's low
     CPU weight, and compare its frame rate with the same cart alone.

Before ABI v4 the GL cart was the 16 MB Godot platformer, which is v3.

  python3 tests/library_pi_test.py
"""

import json
import os
import random
import socket
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SPIKE = os.path.dirname(HERE)
CM = os.path.expanduser("~/couchmix")
RT = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
REAL_URL = "https://raw.githubusercontent.com/wasmcart/wasmcart/v0.31.0/test/fixtures/savecart.wasc"
GL_CART = "apitest.wasc"


class Sup:
    def __init__(self):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(os.path.join(RT, "couchmix.sock"))
        self.f = self.s.makefile("r")
        self.events = []

    def call(self, cmd, **kw):
        self.s.sendall((json.dumps({"cmd": cmd, "t": time.monotonic(), **kw}) + "\n").encode())
        while True:
            msg = json.loads(self.f.readline())
            if msg.get("reply_to") == cmd:
                return msg
            self.events.append(msg)

    def wait_event(self, pred, timeout):
        end = time.monotonic() + timeout
        self.s.settimeout(1.0)
        try:
            while time.monotonic() < end:
                for e in self.events:
                    if pred(e):
                        self.events.remove(e)
                        return e
                try:
                    line = self.f.readline()
                except (socket.timeout, TimeoutError):
                    continue
                if line:
                    self.events.append(json.loads(line))
        finally:
            self.s.settimeout(None)
        return None

    def wait_state(self, want, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.call("status").get("state") == want:
                return True
            time.sleep(0.1)
        return False


def fps(frames_path, since_us):
    us = [int(l.split()[1]) for l in open(frames_path) if l.strip()]
    us = [u for u in us if u >= since_us]
    return (len(us) - 1) / ((us[-1] - us[0]) / 1e6) if len(us) > 2 else 0.0


def last_frames():
    runs = os.path.join(CM, "results", "runs")
    files = sorted((f for f in os.listdir(runs) if f.endswith(".frames")),
                   key=lambda f: os.path.getmtime(os.path.join(runs, f)))
    return os.path.join(runs, files[-1])


def main():
    sup = Sup()
    out = {}

    # 1. A real cart from a real host.
    t0 = time.monotonic()
    r = sup.call("add", url=REAL_URL)
    gid = r.get("id")
    if r.get("duplicate"):
        sup.call("uninstall", id=gid)
        sup.call("download", id=gid)
    done = sup.wait_event(lambda e: e.get("event") == "download" and e.get("id") == gid
                          and e.get("state") in ("installed", "failed"), 180)
    out["real_download"] = {"state": done and done.get("state"), "s": round(time.monotonic() - t0, 1),
                            "error": done and done.get("error")}
    if done and done.get("state") == "installed":
        sup.call("reset_failures", game=gid)
        sup.call("launch", game=gid)
        sup.wait_state("running")
        time.sleep(4)
        sup.call("quit")
        sup.wait_state("idle")
        time.sleep(0.5)
        rec = sup.call("game", id=gid).get("game") or {}
        save = os.path.join(CM, "saves", "default", gid + ".sav")
        out["save"] = {"exists": os.path.exists(save), "size": os.path.getsize(save) if os.path.exists(save) else None,
                       "has_save": rec.get("has_save"), "save_state": rec.get("save_state"),
                       "outside_library": not os.path.exists(os.path.join(CM, "library", gid, gid + ".sav"))}

    # 2. Validate the GL cart as an install would.
    t = time.monotonic()
    p = subprocess.run([sys.executable, os.path.join(SPIKE, "library", "validate.py"),
                        os.path.join(CM, "carts", GL_CART)], capture_output=True, text=True)
    out["validate_gl_cart"] = {"s": round(time.monotonic() - t, 2), "ok": p.returncode == 0,
                               "tail": p.stdout.strip().splitlines()[-1:] if p.stdout else p.stderr[-200:]}

    # 3. The GL cart's frame rate with a big download running.
    big_dir = os.path.join(CM, "bigcart")
    os.makedirs(big_dir, exist_ok=True)
    big = os.path.join(big_dir, "big200.wasc")
    if not os.path.exists(big):
        with zipfile.ZipFile(os.path.join(CM, "carts", "probe.wasc")) as z:
            man, wasm = z.read("manifest.json"), z.read("cart.wasm")
        with zipfile.ZipFile(big, "w", zipfile.ZIP_STORED) as z:
            z.writestr("manifest.json", man)
            z.writestr("cart.wasm", wasm)
            with z.open("assets/noise.bin", "w") as f:
                for _ in range(200):
                    f.write(random.randbytes(1 << 20))
        os.sync()  # don't leave 200 MB of writeback for everything else to wait on
    server = subprocess.Popen([sys.executable, os.path.join(HERE, "fault_server.py"), "serve",
                               "--dir", big_dir, "--host", "127.0.0.1", "--port", "8765"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        sup.call("reset_failures", cart=GL_CART)
        sup.call("launch", cart=GL_CART)
        sup.wait_state("running", 60)
        time.sleep(12)  # past the first frames and shader compiles
        frames = last_frames()
        base_from = int(time.monotonic() * 1e6)
        time.sleep(20)
        alone = fps(frames, base_from)
        r = sup.call("add", url="http://127.0.0.1:8765/big200.wasc?run=%d" % int(time.time()))
        big_id = r.get("id")
        dl_from = int(time.monotonic() * 1e6)
        t = time.monotonic()
        done = sup.wait_event(lambda e: e.get("event") == "download" and e.get("id") == big_id
                              and e.get("state") in ("installed", "failed"), 600)
        took = time.monotonic() - t
        during = fps(frames, dl_from)
        sup.call("quit")
        sup.wait_state("idle", 15)
        out["gl_cart_with_download"] = {"fps_alone": round(alone, 1), "fps_during_download": round(during, 1),
                                        "download_state": done and done.get("state"), "download_error": done and done.get("error"),
                                        "download_s": round(took, 1),
                                        "MB_per_s": round(200 / took, 1) if took else None}
        if big_id:
            sup.call("remove", id=big_id)
    finally:
        server.terminate()
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
