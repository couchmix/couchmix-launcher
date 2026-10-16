#!/usr/bin/env python3
"""library_pi_test.py: the library on the real Pi (milestone 003, task 8).

Runs against the live supervisor (and launcher) on the Pi:

  1. Add the native savecart (spike/tests/fixtures) by URL, from a server
     on the Pi, download it, play it, quit, and find its save in its save
     directory under saves/, outside the library (milestone 021).
  2. Validate a 200 MB cart (probe and 200 MB of noise) the way an install
     does (every entry inflated once for its CRC) and time it.
  3. Play the GL cart (hello_gl) while that cart downloads at the
     worker's low CPU weight, and compare its frame rate with it alone.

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
SERVER = "http://127.0.0.1:8765"
GL_CART = "hello_gl.cmx"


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


def big_cart(big_dir):
    """probe and 200 MB of noise: near the old 256 MiB cart cap."""
    big = os.path.join(big_dir, "big200.cmx")
    if not os.path.exists(big):
        with zipfile.ZipFile(os.path.join(SPIKE, "carts", "out", "probe.cmx")) as src, \
                zipfile.ZipFile(big, "w", zipfile.ZIP_STORED) as z:
            for info in src.infolist():
                z.writestr(info, src.read(info))
            with z.open("assets/noise.bin", "w") as f:
                for _ in range(200):
                    f.write(random.randbytes(1 << 20))
        os.sync()  # don't leave 200 MB of writeback for everything else to wait on
    return big


def main():
    sup = Sup()
    out = {}
    serve_dir = os.path.join(CM, "bigcart")
    os.makedirs(serve_dir, exist_ok=True)
    with open(os.path.join(SPIKE, "tests", "fixtures", "savecart.cmx"), "rb") as f, \
            open(os.path.join(serve_dir, "savecart.cmx"), "wb") as out_f:
        out_f.write(f.read())
    big = big_cart(serve_dir)
    server = subprocess.Popen([sys.executable, os.path.join(HERE, "fault_server.py"), "serve",
                               "--dir", serve_dir, "--host", "127.0.0.1", "--port", "8765"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.5)
    try:
        run(sup, out, big)
    finally:
        server.terminate()
    print(json.dumps(out, indent=2))


def run(sup, out, big):
    # 1. The native savecart, by URL.
    t0 = time.monotonic()
    r = sup.call("add", url=f"{SERVER}/savecart.cmx?run={int(time.time())}")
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
        # The game's save directory, under the profile that played it.
        save = os.path.join(rec.get("save_path") or os.path.join(CM, "saves", "default", gid), "savecart.sav")
        out["save"] = {"exists": os.path.exists(save), "size": os.path.getsize(save) if os.path.exists(save) else None,
                       "has_save": rec.get("has_save"), "save": rec.get("save"),
                       "outside_library": not os.path.exists(os.path.join(CM, "library", gid, "root", "savecart.sav"))}

    # 2. Validate the big cart as an install would.
    t = time.monotonic()
    p = subprocess.run([sys.executable, os.path.join(SPIKE, "library", "validate.py"), big],
                       capture_output=True, text=True)
    out["validate_big_cart"] = {"s": round(time.monotonic() - t, 2), "ok": p.returncode == 0,
                                "tail": p.stdout.strip().splitlines()[-1:] if p.stdout else p.stderr[-200:]}

    # 3. The GL cart's frame rate with a big download running.
    try:
        sup.call("reset_failures", cart=GL_CART)
        sup.call("launch", cart=GL_CART)
        sup.wait_state("running", 60)
        time.sleep(12)  # past the first frames and shader compiles
        frames = last_frames()
        base_from = int(time.monotonic() * 1e6)
        time.sleep(20)
        alone = fps(frames, base_from)
        r = sup.call("add", url=f"{SERVER}/big200.cmx?run={int(time.time())}")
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
        sup.call("quit")


if __name__ == "__main__":
    main()
