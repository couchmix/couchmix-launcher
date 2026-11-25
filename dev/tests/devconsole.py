"""A dev console container for the tests and measure.py: docker run and
stop, docker exec, the supervisor's socket, and the state volume's files.
Standard library only; the Mac needs Docker and nothing else.

The image is couchmix-dev (dev/Dockerfile), or COUCHMIX_DEV_IMAGE. The
container runs with couchmix-dev's JAIL_OPTS, so the runner can build the
games' bwrap jails.
"""

import json
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import rfb  # noqa: E402

IMAGE = os.environ.get("COUCHMIX_DEV_IMAGE", "couchmix-dev")
HOME = "/home/couch"
STATE = HOME + "/couchmix"
RESULTS = STATE + "/results"
CONSOLE_CARTS = HOME + "/couchmix-console/carts/out"
REPO = os.path.dirname(os.path.dirname(HERE))
# couchmix-dev's JAIL_OPTS (test_tool checks they're the same): user
# namespaces and a /proc bwrap may mount again, and TUN for a game's network.
JAIL_OPTS = ("--security-opt", "seccomp=unconfined", "--security-opt", "systempaths=unconfined",
             "--security-opt", "apparmor=unconfined", "--device", "/dev/net/tun")

# Run inside the container: one command to the supervisor, its reply.
SUP = r"""
import json, socket, sys
msg = json.loads(sys.argv[1])
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(10)
s.connect("/tmp/xdg/couchmix.sock")
s.sendall((json.dumps(msg) + "\n").encode())
for line in s.makefile("rb"):
    m = json.loads(line)
    if m.get("reply_to") == msg["cmd"]:
        print(json.dumps(m))
        break
"""


def docker(*args, check=True, timeout=60, binary=False):
    r = subprocess.run(["docker", *args], capture_output=True, timeout=timeout, text=not binary)
    if check and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])}...: {r.stderr.strip() if not binary else r.stderr}")
    return r


def have_image(image=IMAGE):
    try:
        return docker("image", "inspect", image, check=False, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Console:
    """One container, its name, its state volume and the Mac port its VNC
    is published on."""

    def __init__(self, name, volume, mode=None, image=IMAGE, port=None):
        self.name, self.volume, self.mode, self.image = name, volume, mode, image
        self.port = port or free_port()

    # ── lifecycle ──
    def seed(self, *carts):
        """Put the image's own test carts (console/carts/out) into the
        volume's carts/ before up, so the launcher lists them at once."""
        for c in carts:
            docker("run", "--rm", "-v", f"{self.volume}:{STATE}", "--entrypoint", "cp", self.image,
                   f"{CONSOLE_CARTS}/{c}", f"{STATE}/carts/")

    def up(self, timeout=30):
        args = ["run", "-d", "--rm", "--name", self.name, *JAIL_OPTS,
                "-p", f"127.0.0.1:{self.port}:5900", "-v", f"{self.volume}:{STATE}"]
        if self.mode:
            args += ["-e", f"COUCHMIX_DEV_MODE={self.mode}"]
        docker(*args, self.image)
        deadline = time.monotonic() + timeout
        while True:
            try:
                rfb.RFB(port=self.port, timeout=2, warmup=0).close()
                return
            except (OSError, rfb.RFBError):
                if time.monotonic() > deadline:
                    raise RuntimeError(f"no VNC on {self.port} after {timeout}s:\n{self.logs()}")
                time.sleep(0.2)

    def down(self, timeout=30):
        """docker stop: the entrypoint quits the game (it saves), then the
        rest. Returns how long it took."""
        t = time.monotonic()
        docker("stop", "-t", "15", self.name, check=False, timeout=timeout)
        while docker("container", "inspect", self.name, check=False).returncode == 0:
            if time.monotonic() - t > timeout:
                raise RuntimeError(f"{self.name} still there after {timeout}s")
            time.sleep(0.1)
        return time.monotonic() - t

    def kill(self):
        docker("rm", "-f", self.name, check=False)

    def drop_volume(self):
        docker("volume", "rm", "-f", self.volume, check=False)

    def logs(self):
        return docker("logs", self.name, check=False).stdout

    # ── inside ──
    def exec(self, *args, check=True, binary=False, timeout=60):
        return docker("exec", self.name, *args, check=check, binary=binary, timeout=timeout)

    def sup(self, cmd, **kw):
        """A command to the supervisor; its reply."""
        out = self.exec("python3", "-c", SUP, json.dumps({"cmd": cmd, **kw})).stdout
        return json.loads(out)

    def read(self, path):
        """A file in the container as bytes, or None."""
        r = self.exec("cat", path, check=False, binary=True)
        return r.stdout if r.returncode == 0 else None

    def jsonl(self, name, since=0.0):
        """results/<name> as records, those at or after since (the
        container's CLOCK_MONOTONIC). The supervisor writes its events from
        a thread of its own (milestone 021): sync_log first, so what it has
        logged is in the file."""
        if name == "events.jsonl":
            self.sup("sync_log")
        out = []
        for line in (self.read(f"{RESULTS}/{name}") or b"").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("t", 0) >= since:
                out.append(e)
        return out

    def clock(self):
        """The container's CLOCK_MONOTONIC (the clock every log uses)."""
        return float(self.exec("python3", "-c", "import time; print(time.monotonic())").stdout)

    def copy_in(self, local, path):
        docker("cp", local, f"{self.name}:{path}")

    def vnc(self, **kw):
        return rfb.RFB(port=self.port, **kw)
