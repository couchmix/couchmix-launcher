#!/usr/bin/env python3
"""Browser gamepad check for the disposable guest created by msb-cart.sh."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
CART = "browser-pad.cmx"
RPC = """
import json, socket, sys
with socket.socket(socket.AF_UNIX) as sock:
    sock.settimeout(15)
    sock.connect('/tmp/xdg/couchmix.sock')
    with sock.makefile('rw') as stream:
        request = json.loads(sys.argv[1])
        stream.write(json.dumps(request) + '\\n')
        stream.flush()
        for line in stream:
            reply = json.loads(line)
            if reply.get('reply_to') == request['cmd']:
                print(json.dumps(reply))
                break
"""


def verify(name, port):
    def guest(*args, data=None):
        cmd = ["msb", "--local", "exec", "--stream", "--user", "couch", "-e", "XDG_RUNTIME_DIR=/tmp/xdg",
               "-e", "WAYLAND_DISPLAY=wayland-0", name, "--", *args]
        return subprocess.run(cmd, input=data or b"", check=True, stdout=subprocess.PIPE, timeout=25).stdout

    def call(cmd, **fields):
        reply = json.loads(guest("python3", "-c", RPC, json.dumps(dict(fields, cmd=cmd))))
        if not reply.get("ok"):
            raise RuntimeError(reply)
        return reply

    def until(description, read, expected):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            actual = read()
            if actual == expected:
                print(f"PASS {description}: {actual}", flush=True)
                return
            time.sleep(.1)
        raise RuntimeError(f"{description}: expected {expected!r}, last reading {actual!r}")

    def pixel():
        # SDL's window may occupy part of the output after a compositor mode
        # change. Locate the template's solid colored square anywhere in frame.
        ppm = guest("grim", "-s", "0.25", "-t", "ppm", "-")
        magic, _, depth, rgb = ppm.split(b"\n", 3)
        assert (magic, depth) == (b"P6", b"255")
        colors = Counter(zip(rgb[::3], rgb[1::3], rgb[2::3]))
        for color in ((79, 227, 207), (245, 148, 65)):
            if colors[color] >= 20:
                return color
        return None

    with tempfile.TemporaryDirectory() as work:
        src = Path(work) / "browser-pad"
        target = Path(work) / CART
        cli = [sys.executable, ROOT / "dev/couchmix-dev"]
        subprocess.run(cli + ["new", src], check=True)
        subprocess.run(cli + ["-C", src, "build"], check=True)
        subprocess.run(cli + ["pack", src / "build/cart", "-o", target], check=True)
        for part in (target, target.with_suffix(".cmx.json")):
            guest("tee", "/home/couch/couchmix/carts/" + part.name, data=part.read_bytes())

    until("console services ready", lambda: guest("sh", "-c",
          "test -S /tmp/xdg/couchmix.sock && test -S /tmp/xdg/couchmix-input.sock && echo ready || :").strip(),
          b"ready")
    until("supervisor ready", lambda: call("status")["state"], "idle")
    call("prepare_dev_cart", cart=CART)
    with sync_playwright() as playwright:
        with playwright.chromium.launch(executable_path=os.getenv("COUCHMIX_TEST_CHROMIUM")) as browser:
            page = browser.new_page()
            page.add_init_script("""
                window.testPad = {index: 3, mapping: "standard", buttons: [], axes: [0,0,0,0]};
                Object.defineProperty(navigator, "getGamepads", {value: () => [window.testPad]});
            """)
            page.goto(f"http://127.0.0.1:{port}/")
            page.locator("summary").click()
            page.wait_for_function("document.querySelector('#pads').textContent === '1 controller'", timeout=8000)
            call("launch", cart=CART)
            try:
                until("jailed SDL3 cart running", lambda: call("status")["state"], "running")
                node = guest("stat", "-c", "%F %t:%T", "/dev/couchmix-pads/event0").decode().strip()
                print("Published uinput gamepad:", node, flush=True)
                assert node.startswith("character special file"), node
                if guest("uname", "-m").strip() == b"x86_64":
                    print(guest("/usr/local/bin/check-evdev").decode().strip(), flush=True)
                until("SDL3 initial color", pixel, (79, 227, 207))
                page.evaluate("window.testPad.buttons = [{pressed:true}]")
                until("SDL3 handled browser A", pixel, (245, 148, 65))
                # A held button must be released when the slot disconnects.
                page.locator("#pad-toggle").click()
                until("supervisor paused on pad disconnect", lambda: call("status")["state"], "paused")
                page.evaluate("window.testPad.buttons = []")
                page.locator("#pad-toggle").click()
                page.wait_for_function("document.querySelector('#pads').textContent === '1 controller'")
                call("resume")
                until("SDL3 resumed with neutral controller", pixel, (245, 148, 65))
                page.evaluate("window.testPad.buttons = [{pressed:true}]")
                until("SDL3 handled A again on the reconnected slot", pixel, (79, 227, 207))
                page.evaluate("window.testPad.buttons = []")
            finally:
                call("quit")
                until("normal quit", lambda: call("status")["state"], "idle")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name", help="disposable sandbox from msb-cart.sh")
    p.add_argument("port", type=int, help="viewer port forwarded on host loopback")
    args = p.parse_args()
    verify(args.name, args.port)
