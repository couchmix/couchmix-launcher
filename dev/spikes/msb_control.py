#!/usr/bin/env python3
"""Exercise the Couchmix AGENT and FOLLOW protocols, and measure SIGTERM save behavior.

Requires msb v0.8.4, virtualization, and the Python OCI image. Creates an
isolated sandbox and volume and removes them on exit. --agent-sandbox may
point at an already-running Python guest to test exec there as well.
"""
import argparse
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
from queue import Queue
import runpy
import subprocess
import threading
import time
import uuid


CLI = runpy.run_path(str(Path(__file__).resolve().parents[1] / "couchmix-dev"))
SERVICE_TEMPLATE = """
import os, signal, time

def record(name):
    with open('/mnt/state/' + name, 'wb') as f:
        f.write(b'written')
        f.flush()
        os.fsync(f.fileno())

def save(sig, frame):
    record('received-term')
    time.sleep({delay!r})   # A game can take time to finish serializing its save.
    record('save-complete')
    raise SystemExit(0)

signal.signal(signal.SIGTERM, save)
record('service-ready')
print('couchmix-probe-ready', flush=True)
while True:
    signal.pause()
"""

INIT_HANDOFF_TEMPLATE = """
import ctypes, os, signal, subprocess, sys, time

RB_POWER_OFF = 0x4321fedc
libc = ctypes.CDLL(None, use_errno=True)
stopping = False

def on_term(sig, frame):
    global stopping
    stopping = True

signal.signal(signal.SIGTERM, on_term)
child = subprocess.Popen([sys.executable, "-c", {service!r}])
child_exited = False

def reap():
    global child_exited
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid <= 0:
                break
            if pid == child.pid:
                child_exited = True
        except ChildProcessError:
            break

while not stopping and not child_exited:
    reap()
    time.sleep(0.05)

if not child_exited:
    try:
        os.kill(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        child_exited = True

while not child_exited:
    reap()
    time.sleep(0.05)

libc.sync()
libc.umount2(b"/mnt/state", 0)
libc.sync()
libc.reboot(RB_POWER_OFF)
time.sleep(60)
"""


def msb(*args, timeout=90):
    result = subprocess.run(["msb", *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, timeout=timeout, check=True)
    return result.stdout


class Target:
    def __init__(self, name, home):
        self.name = name
        self.home = home

    def python(self, script, *args):
        return ["msb", "exec", "--stream", "-q", "-e", "HOME=" + self.home,
                self.name, "--", "python3", "-c", script, *args]


def verify(condition, message):
    if not condition:
        raise SystemExit("FAIL " + message)
    print("PASS", message, flush=True)


def probe_agent(name):
    home = "/tmp/couchmix-probe-" + uuid.uuid4().hex
    target = Target(name, home)
    with ExitStack() as cleanup:
        cleanup.callback(msb, "exec", name, "--", "rm", "-rf", home)
        agent = CLI["Agent"](target)
        cleanup.callback(agent.close)
        verify(agent.hello["home"] == home, "AGENT hello on open stdin")
        payload = bytes(range(256)) * 16385
        digest = hashlib.sha256(payload).hexdigest()
        response = agent.put("carts/probe.bin", data=payload, reserve=0)
        verify(response["sha256"] == digest, f"AGENT binary put ({len(payload)} bytes, {digest})")
        verify(agent.op("space", path="carts/probe.bin")["there"] == len(payload),
               "AGENT replies after binary upload on the same connection")

        log = "results/runs/1-probe.log"
        agent.put(log, data=b"initial\n", reserve=0)
        with subprocess.Popen(target.python(CLI["FOLLOW"], "1", "1"),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as follow:
            try:
                lines = Queue()

                def read():
                    for line in follow.stdout:
                        lines.put(line)

                threading.Thread(target=read, daemon=True).start()
                verify(lines.get(timeout=10) == b"== 1-probe.log\n" and
                       lines.get(timeout=10) == b"initial\n", "FOLLOW delivers initial lines")
                agent.put(log, data=b"initial\nchanged\n", reserve=0)
                verify(lines.get(timeout=10) == b"changed\n", "FOLLOW delivers a live line")
                follow.stdin.close()
                verify(follow.wait(timeout=10) == 0, "FOLLOW exits on stdin EOF")
            finally:
                if follow.poll() is None:
                    follow.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="python:3.13-alpine")
    parser.add_argument("--agent-sandbox")
    parser.add_argument("--small-guest", action="store_true",
                        help="use one vCPU and 256 MiB for each new guest")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init-handoff", action="store_true",
                      help="hand off PID 1 to a guest init that waits for the workload on direct msb stop")
    mode.add_argument("--signal-first", action="store_true",
                      help="signal a managed workload and wait before powering off the VM")
    parser.add_argument("--save-delay", type=float, default=1.0,
                        help="seconds the workload sleeps between SIGTERM and completing its save")
    args = parser.parse_args()
    os.environ["MSB_BACKEND"] = "local"
    name = "cmx-gate-" + uuid.uuid4().hex[:12]
    volume = name + "-vol"
    service = SERVICE_TEMPLATE.format(delay=args.save_delay)
    if args.agent_sandbox:
        probe_agent(args.agent_sandbox)
    with ExitStack() as cleanup:
        msb("volume", "create", volume)
        cleanup.callback(msb, "volume", "rm", volume)
        cleanup.callback(msb, "rm", "--force", name)
        size = ["-c", "1", "-m", "256M"] if args.small_guest else []
        sandbox_args = [*size, "--name", name, "-v", volume + ":/mnt/state"]
        service_args = ["--", "python3", "-c", service]
        if args.init_handoff:
            init_script = INIT_HANDOFF_TEMPLATE.format(service=service)
            msb("create", *sandbox_args,
                "--init", "/usr/local/bin/python3",
                "--init-arg", "-c", "--init-arg", init_script,
                args.image)
            log_args = ["logs", "--source", "system", name]
        elif args.signal_first:
            msb("create", *sandbox_args, args.image)
            job = msb("exec", "-d", name, *service_args).decode().strip()
            log_args = ["logs", "--job", job, name]
        else:
            msb("run", "-d", *sandbox_args, args.image, *service_args)
            log_args = ["logs", name]
        if not args.agent_sandbox:
            probe_agent(name)
        end = time.monotonic() + 15
        while b"couchmix-probe-ready" not in msb(*log_args):
            if time.monotonic() >= end:
                raise RuntimeError("console log never included service readiness")
            time.sleep(.2)
        verify(True, "console stdout visible through msb logs")
        if args.signal_first:
            msb("signal", "--job", job, "--signal", "TERM", name)
            msb("wait", "--job", job, "-t", "10s", name)
        t0 = time.monotonic()
        msb("stop", "-t", "30", name)
        stop_elapsed = time.monotonic() - t0
        print(f"msb stop -t 30 finished in {stop_elapsed:.3f}s", flush=True)
        # Use a fresh VM to distinguish volume persistence from root-disk persistence.
        markers = msb("run", *size, "-v", volume + ":/mnt/state:ro", args.image,
                      "--", "ls", "-1", "/mnt/state").splitlines()
        print("Files recovered from named volume:", markers, flush=True)
        verify(b"service-ready" in markers, "volume persists across guest stop")
        verify(b"received-term" in markers, "SIGTERM reached the workload")
        verify(b"save-complete" in markers, f"{args.save_delay:g}-second SIGTERM save completed")


if __name__ == "__main__":
    main()
