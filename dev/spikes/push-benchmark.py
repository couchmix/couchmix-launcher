#!/usr/bin/env python3
"""Measure ZIP_STORED push + durable preparation on a paired console over Wi-Fi.

From a Linux or macOS checkout: python3 dev/spikes/push-benchmark.py CONSOLE_ID
"""
import argparse
import io
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

REPO = Path(__file__).resolve().parents[2]
CLI = runpy.run_path(str(REPO / "dev/couchmix-dev"))
sys.path.insert(0, str(REPO / "console"))
from runner.pack import pack

# Query the interface used for this SSH connection, not other active NICs.
REMOTE_NETWORK = """
import json, os, subprocess
from pathlib import Path
client = os.environ["SSH_CONNECTION"].split()[0]
nic = json.loads(subprocess.check_output(["ip", "-j", "route", "get", client]))[0]["dev"]
device = Path("/sys/class/net") / nic
print(json.dumps({"interface": nic, "wifi": (device/"wireless").is_dir() or (device/"phy80211").exists(),
                  "model": Path("/proc/device-tree/model").read_bytes().rstrip(b"\\0").decode()}))
"""


def local_wifi(address):
    if sys.platform.startswith("linux"):
        out = subprocess.check_output(["ip", "-j", "route", "get", address])
        nic = json.loads(out)[0]["dev"]
        device = Path("/sys/class/net") / nic
        return nic if (device / "wireless").is_dir() or (device / "phy80211").exists() else None
    if sys.platform == "darwin":
        route = subprocess.check_output(["route", "-n", "get", address], text=True)
        nic = next((s.split(":", 1)[1].strip() for s in route.splitlines() if s.strip().startswith("interface:")), "")
        ports = subprocess.check_output(["networksetup", "-listallhardwareports"], text=True)
        if any("Hardware Port: Wi-Fi" in group and "Device: " + nic in group.splitlines()
               for group in ports.split("\n\n")):
            return nic
    return None


# Start the checkout's supervisor with its HOME and runtime directory in
# a disposable directory on the same filesystem as carts. The agent sees only
# this private socket and cart directory. EOF on the SSH pipe finishes both.
GUEST = """
import os, subprocess, sys, tempfile, time
from pathlib import Path
home = Path.home()
supervisor = Path(sys.argv[2]) / "supervisor/couchmix_supervisor.py"
if not supervisor.is_file():
    sys.exit("the staged checkout supervisor is missing")
with tempfile.TemporaryDirectory(prefix=".push-bench-", dir=home/"couchmix") as private:
    root = Path(private)
    rt = root / "run"
    rt.mkdir(mode=0o700)
    (root/"couchmix/carts").mkdir(parents=True)
    env = {**os.environ, "HOME": private, "XDG_RUNTIME_DIR": str(rt),
           "COUCHMIX_SOCKET": str(rt/"couchmix.sock"), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.Popen([sys.executable, str(supervisor), "--no-scope", "--focus", "none"],
                            env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr)
    try:
        deadline = time.monotonic() + 15
        while not (rt/"couchmix.sock").is_socket():
            if proc.poll() is not None or time.monotonic() > deadline:
                sys.exit("benchmark supervisor failed to start")
            time.sleep(.05)
        subprocess.run([sys.executable, "-c", sys.argv[1]], env=env, check=True)
    finally:
        proc.terminate()
        proc.wait(timeout=10)
"""


STAGE = """
import io, sys, tempfile, zipfile
from pathlib import Path
with tempfile.TemporaryDirectory(prefix=".push-code-", dir=Path.home()/"couchmix") as root:
    size = int(sys.stdin.buffer.readline())
    data = sys.stdin.buffer.read(size)
    if len(data) != size:
        sys.exit("incomplete supervisor snapshot")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(root)
    print(root, flush=True)
    sys.stdin.buffer.read()  # EOF releases the private directory, also on SSH disconnect
"""


@contextmanager
def checkout_code(target):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for package in ("supervisor", "library", "runner"):
            for path in sorted((REPO / "console" / package).glob("*.py")):
                z.write(path, package + "/" + path.name)
    data = buffer.getvalue()
    with subprocess.Popen(target.python(STAGE), stdin=subprocess.PIPE, stdout=subprocess.PIPE) as upload:
        try:
            upload.stdin.write(str(len(data)).encode("ascii") + b"\n" + data)
            upload.stdin.flush()
            root = upload.stdout.readline().decode().strip()
            if not root.startswith("/") or "/.push-code-" not in root:
                raise RuntimeError("could not stage the checkout's supervisor")
            yield root
        finally:
            upload.stdin.close()
            if upload.wait(timeout=15):
                raise RuntimeError("could not clean up checkout supervisor files")


class BenchTarget:
    def __init__(self, board, code):
        self.board = board
        self.code = code

    def python(self, agent):
        return self.board.python(GUEST, agent, self.code)


class BaselineAgent(CLI["Agent"]):
    """Observe the archive frame on the existing SSH stream."""

    def __init__(self, target, archive):
        self.archive = archive
        self.archive_bytes = 0
        super().__init__(target)

    def send_bytes(self, msg, data, src):
        super().send_bytes(msg, data, src)
        if src is not None and Path(src) == self.archive:
            self.archive_bytes += msg["size"]


def make_cart(directory):
    tree = directory / "game"
    (tree / "bin").mkdir(parents=True)
    with zipfile.ZipFile(REPO / "console/carts/out/hello_sdl3.cmx") as z:
        (tree / "bin/hello_sdl3").write_bytes(z.read("bin/hello_sdl3"))
    shutil.copy(REPO / "console/carts/manifests/hello_sdl3.json", tree / "manifest.json")
    # Incompressible bytes also avoid an unrealistically cheap transfer if the
    # operator has SSH compression enabled. Fixture preparation is untimed.
    with (tree / "assets.bin").open("wb") as f:
        for _ in range(64):
            f.write(os.urandom(1 << 20))
    result = directory / "benchmark.cmx"
    pack(str(tree), str(result), compress=False)
    with zipfile.ZipFile(result) as archive:
        assert all(i.compress_type == zipfile.ZIP_STORED for i in archive.infolist())
    return result


@contextmanager
def board_claim(target, directory):
    # Use the exact paired SSH identity and host key for the claim.sh connection
    # too. Only claim.sh receives this private PATH.
    ssh = shutil.which("ssh")
    if ssh is None:
        raise RuntimeError("ssh is required")
    helper = directory / "ssh"
    helper.write_text("#!/bin/sh\nexec " + shlex.join([ssh, *target.ssh()[1:]]) + ' "$@"\n')
    helper.chmod(0o700)
    claim_env = {**os.environ, "PATH": str(directory) + os.pathsep + os.environ["PATH"]}
    claim = [str(REPO / "console/pi/claim.sh"), target.host]
    who = "push-bench-" + uuid.uuid4().hex
    subprocess.run([*claim, who, "ZIP_STORED Wi-Fi push benchmark", "10", "--no-wait"],
                   env=claim_env, stdout=sys.stderr, check=True)
    try:
        yield
    finally:
        subprocess.run([*claim, "release", who], env=claim_env, stdout=sys.stderr, check=True)


def benchmark(target, directory, code):
    source = make_cart(directory)
    remote = json.loads(subprocess.check_output(target.python(REMOTE_NETWORK), timeout=15))
    board = remote["model"]
    if "Raspberry Pi 5" not in board and "rock 5c" not in board.lower():
        raise RuntimeError(f"unrecognized benchmark board: {CLI['clean_text'](board)}")
    wifi = {"board": remote["interface"]} if remote["wifi"] else {"client": local_wifi(target.addr)}
    if not any(wifi.values()):
        raise RuntimeError("the SSH route has no verified Wi-Fi interface")
    with closing(CLI["Agent"](target)) as live:
        status = live.sup("status")
        if status.get("state") != "idle":
            raise RuntimeError("the shared console is busy")
    samples = []
    # A new agent (and private supervisor) each time guarantees a cold
    # dev install, never the existing-install fast path.
    for _ in range(3):
        with closing(BaselineAgent(BenchTarget(target, code), source)) as agent:
            started = time.monotonic()
            result = CLI["install_cart"](agent, source.name, str(source))
            elapsed = time.monotonic() - started
            if not result["uploaded"] or result["reused"]:
                raise RuntimeError("expected a fresh, fully uploaded installation")
            if agent.archive_bytes != source.stat().st_size:
                raise RuntimeError("the baseline requires one complete ZIP_STORED archive transfer")
            samples.append({"seconds": elapsed, "prepare_s": result["took_s"],
                            "archive_payload_bytes": agent.archive_bytes})
    median = statistics.median(s["seconds"] for s in samples)
    return {"board": board, "wifi_interface": wifi, "archive_bytes": source.stat().st_size,
            "compression": "ZIP_STORED", "samples": samples, "median_s": median,
            "delta_sync_required": median > 3}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("console", help="ID or name of a paired board")
    args = p.parse_args()
    target = CLI["console_for"](args.console, CLI["load_consoles"]())
    if not isinstance(target, CLI["PinnedConsole"]):
        p.error("choose a paired console ID or name")
    with tempfile.TemporaryDirectory() as scratch:
        with board_claim(target, Path(scratch)), checkout_code(target) as code:
            result = benchmark(target, Path(scratch), code)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
