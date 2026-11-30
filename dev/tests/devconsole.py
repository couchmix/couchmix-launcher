"""A dev console container for the tests: docker run and rm, its state
volume, and its VNC. Standard library only; the Mac needs Docker and
nothing else.

The image is couchmix-dev (dev/Dockerfile), or COUCHMIX_DEV_IMAGE. The
container runs with couchmix-dev's JAIL_OPTS, so the runner can build the
games' bwrap jails.
"""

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
REPO = os.path.dirname(os.path.dirname(HERE))
# couchmix-dev's JAIL_OPTS (test_tool checks they're the same): user
# namespaces and a /proc bwrap may mount again.
JAIL_OPTS = ("--security-opt", "seccomp=unconfined", "--security-opt", "systempaths=unconfined",
             "--security-opt", "apparmor=unconfined")


def docker(*args, check=True, timeout=60):
    r = subprocess.run(["docker", *args], capture_output=True, timeout=timeout, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args[:3])}...: {r.stderr.strip()}")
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

    def __init__(self, name, volume):
        self.name, self.volume = name, volume
        self.port = free_port()

    def up(self, timeout=30):
        args = ["run", "-d", "--rm", "--name", self.name, *JAIL_OPTS,
                "-p", f"127.0.0.1:{self.port}:5900", "-v", f"{self.volume}:{STATE}"]
        docker(*args, IMAGE)
        deadline = time.monotonic() + timeout
        while True:
            try:
                rfb.RFB(port=self.port, timeout=2, warmup=0).close()
                return
            except (OSError, rfb.RFBError):
                if time.monotonic() > deadline:
                    raise RuntimeError(f"no VNC on {self.port} after {timeout}s:\n{self.logs()}")
                time.sleep(0.2)

    def kill(self):
        docker("rm", "-f", self.name, check=False)

    def drop_volume(self):
        docker("volume", "rm", "-f", self.volume, check=False)

    def logs(self):
        return docker("logs", self.name, check=False).stdout

    def vnc(self, **kw):
        return rfb.RFB(port=self.port, **kw)
